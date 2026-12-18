import json
from dataclasses import replace
from pathlib import Path
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

import config
from audio_synth import SpatialAudioEngine
from auditory_budget import BudgetDecision
from depth_engine import ObstacleDetectionResult, inference_health_error
from main import DesktopInference, _watch_health
from system_health import Phase, SystemHealth
from video_capture import ThreadedCamera


class Clock:
    now = 0.0

    def __call__(self):
        return self.now


def critical():
    return BudgetDecision(
        is_active=True, active_obstacle_id=7, pan=1, proximity=0.8, dist_cm=35,
        ttc=float("inf"), threat_level="CRITICAL", volume_factor=1,
        evidence_state="CURRENT", cue_mode="SHARP_PING",
    )


def cue(decision):
    if decision.is_active:
        return "STALE_CRITICAL" if decision.evidence_state == "STALE" else decision.threat_level
    return "FAULT" if decision.sensor_fault else "SILENCE"


class HealthChecks(unittest.TestCase):
    def test_fixed_model_configuration_is_reported_once(self):
        from model_integrity import DepthConfigurationError
        clock = Clock()
        health = SystemHealth(audio_enabled=False, clock=clock)
        calls = []
        def factory():
            calls.append(True)
            raise DepthConfigurationError("CALIBRATION_UNVERIFIED")
        worker = DesktopInference(SimpleNamespace(), health, factory, lambda: 1)
        worker.start()
        worker.thread.join(timeout=2)
        self.assertFalse(worker.thread.is_alive())
        self.assertEqual(len(calls), 1)
        self.assertEqual(health.snapshot().phase, Phase.DEGRADED)
        self.assertIn("CALIBRATION_UNVERIFIED", health.snapshot().reasons)

    def test_invalid_sector_and_quality_are_rejected(self):
        from test_pipeline import _he001_detection
        for sector in ("LEFT", "CENTER", "RIGHT"):
            for invalid in (float("nan"), float("inf"), -float("inf")):
                scene = _he001_detection([])
                scene.sector_dists[sector] = invalid
                self.assertIsNotNone(inference_health_error(scene))
            scene = _he001_detection([])
            del scene.sector_dists[sector]
            self.assertIsNotNone(inference_health_error(scene))
        for quality in ("DEGRADED", "UNOBSERVABLE", "UNKNOWN", "FAULT", "UNVERIFIED", ""):
            scene = _he001_detection([])
            scene.quality_state = quality
            self.assertIsNotNone(inference_health_error(scene))

    def test_fresh_loss_result_cannot_extend_retained_hazard(self):
        clock = Clock()
        health = SystemHealth(audio_enabled=False, clock=clock)
        health.camera_frame(1, 0.0)
        health.finish(health.begin(1, 0.0), critical())
        clock.now = 0.4
        health.camera_frame(2, clock.now)
        health.finish(health.begin(2, clock.now), replace(critical(), evidence_state="STALE"))
        clock.now = 0.6
        self.assertEqual(Phase.DEGRADED, health.snapshot().phase)
        self.assertEqual("FAULT", cue(health.output()))

    def test_deadline_sweep_and_100_health_recoveries(self):
        clock = Clock()
        health = SystemHealth(audio_enabled=False, clock=clock)
        for cycle in range(100):
            clock.now = cycle * 2.0
            health.camera_frame(cycle + 1, clock.now)
            self.assertTrue(health.finish(health.begin(cycle + 1, clock.now), critical()))
            self.assertEqual(Phase.OPERATIONAL, health.snapshot().phase)
            clock.now += config.HEALTH_DEADLINE_SEC
            self.assertEqual(Phase.FAULT, health.snapshot().phase)
            clock.now += 0.11
            self.assertEqual("FAULT", cue(health.output()))
        print("[HE-002 Python] 100 health fault/recovery cycles detected at 500 ms and expired by 610 ms")

    def test_shared_fault_traces(self):
        cases = json.loads(Path(__file__).with_name("he002_health_cases.json").read_text())["cases"]
        total = 0
        for case in cases:
            clock = Clock()
            health = SystemHealth(audio_enabled=case["audio"], clock=clock)
            ticket = None
            for at, event, arg, phase, output in case["steps"]:
                with self.subTest(case=case["id"], event=event, at=at):
                    clock.now = at
                    if event in ("camera", "work"):
                        self.assertTrue(health.camera_frame(arg, at))
                        if event == "work":
                            ticket = health.begin(arg, at)
                            self.assertIsNotNone(ticket)
                    elif event in ("valid", "invalid"):
                        key, value = arg
                        self.assertTrue(health.camera_frame(key, at))
                        current = health.begin(key, at)
                        self.assertIsNotNone(current)
                        if event == "invalid":
                            self.assertFalse(health.finish(current, error=value))
                        else:
                            self.assertTrue(health.finish(current, critical() if value == "CRITICAL" else BudgetDecision()))
                    elif event in ("fault_decision", "warning_update"):
                        key, value = arg
                        self.assertTrue(health.camera_frame(key, at))
                        ticket_now = health.begin(key, at)
                        if event == "fault_decision":
                            decision = BudgetDecision(sensor_fault=value == "sensor",
                                evidence_state="FAULT" if value == "evidence" else "CURRENT")
                            self.assertFalse(health.finish(ticket_now, decision))
                        else:
                            decision = replace(critical(), threat_level="WARNING", active_obstacle_id=value)
                            self.assertTrue(health.finish(ticket_now, decision))
                    elif event == "reject_frame":
                        self.assertFalse(health.camera_frame(arg[0], float(arg[1])))
                    elif event == "obscured":
                        self.assertTrue(health.camera_frame(arg, at, visible=False))
                    elif event == "late":
                        self.assertFalse(health.finish(ticket, critical()))
                    elif event == "audio_fault":
                        health.audio_failure()
                    elif event == "audio_pcm":
                        health.audio_progress()
                    elif event == "pause":
                        health.set_paused(arg)
                    elif event == "mute":
                        health.set_muted(arg)
                    self.assertEqual(phase, health.snapshot().phase.value)
                    self.assertEqual(output, cue(health.output()))
                    total += 1
        print(f"[HE-002 Python] {len(cases)} shared traces, {total} fault-injection steps")

    def test_watchdog_from_empty_frame_and_hung_worker(self):
        clock = Clock()
        health = SystemHealth(audio_enabled=False, clock=clock)
        camera = ThreadedCamera(source=0, health=health, clock=clock)
        entered = threading.Event()
        unblock = threading.Event()
        stop_watch = threading.Event()
        stalled = threading.Event()
        source = np.zeros((32, 32, 3), np.uint8)

        class Model:
            def infer_depth(self, frame):
                if not entered.is_set():
                    entered.set()
                    unblock.wait(3)
                return np.zeros(frame.shape[:2], np.uint8), np.full(frame.shape[:2], 250, np.float32)

            def detect_obstacle(self, norm, raw, **kwargs):
                return ObstacleDetectionResult(0, 0, (0, 0, 0, 0), 0, 0, 250, "NO_OBSTACLE",
                                               0, False, dict.fromkeys(("LEFT", "CENTER", "RIGHT"), 250),
                                               all_obstacles=[])

        pipeline = DesktopInference(camera, health, Model, lambda: 1.0)
        driver = threading.Thread(target=_watch_health, args=(health, stop_watch), daemon=True)

        def log(message):
            if "[Health] FAULT INFERENCE_TIMEOUT" in str(message):
                stalled.set()

        def wait_until(predicate):
            end = time.monotonic() + 2
            while not predicate() and time.monotonic() < end:
                threading.Event().wait(0.005)
            self.assertTrue(predicate())

        with patch("main.print", side_effect=log):
            driver.start()
            pipeline.start()
            try:
                clock.now = 0.50
                self.assertEqual(("CAMERA",), health.snapshot().reasons)
                clock.now = 0.51
                camera._publish(source, clock.now, {})
                self.assertTrue(entered.wait(2))
                clock.now = 0.9
                camera._publish(source, clock.now, {})
                clock.now = 1.02
                self.assertTrue(stalled.wait(2))
                self.assertIsNone(pipeline.result)
                unblock.set()
                wait_until(lambda: pipeline.result is not None)
                self.assertEqual(2, pipeline.result[0])
                self.assertEqual(Phase.OPERATIONAL, health.snapshot().phase)
                self.assertFalse(health.output().is_active)
            finally:
                unblock.set()
                pipeline.stop()
                stop_watch.set()
                driver.join(1)
        self.assertFalse(pipeline.thread.is_alive())
        self.assertFalse(driver.is_alive())
        print("[HE-002 Python] Independent watchdog fired with camera advancing and DesktopInference blocked")

    def test_atomic_progress_snapshot_and_timestamp_rejection(self):
        clock = Clock()
        health = SystemHealth(audio_enabled=False, clock=clock)
        camera = ThreadedCamera(source=0, health=health, clock=clock)
        self.assertIsNone(camera.read()[0])

        def writer():
            for value in range(1, 101):
                clock.now = value / 100
                camera._publish(np.full((2, 2), value), clock.now, {"i": value})
                time.sleep(0)

        worker = threading.Thread(target=writer)
        worker.start()
        while worker.is_alive():
            frame, key, stamp, lighting = camera.read()
            if frame is not None:
                self.assertEqual((key, key, key / 100), (int(frame[0, 0]), lighting["i"], stamp))
            time.sleep(0)
        worker.join()
        self.assertFalse(camera._publish(np.full((2, 2), 99), 0.99, {"i": 99}))
        self.assertEqual(100, camera.read()[1])
        print("[HE-002 Python] Concurrent capture snapshot published 100 coherent frame/ID/time tuples")

    def test_audio_init_disconnect_and_100_single_owner_recoveries(self):
        clock = Clock()
        health = SystemHealth(clock=clock)
        audio = SpatialAudioEngine(open_stream=False, health=health, clock=clock)
        streams = []
        open_failures = 1

        class Stream:
            active = False
            closed = False

            def start(self):
                self.active = True

            def close(self):
                if self.closed:
                    raise AssertionError("Double close")
                self.active = False
                self.closed = True

        def open_stream(**kwargs):
            nonlocal open_failures
            if open_failures:
                open_failures -= 1
                raise RuntimeError("injected create failure")
            self.assertTrue(all(s.closed for s in streams), "Two audio streams open")
            streams.append(Stream())
            return streams[-1]

        out = np.zeros((audio.BLOCK_FRAMES, 2), np.float32)
        fake_sd = SimpleNamespace(OutputStream=open_stream)
        with patch("audio_synth.sd", fake_sd, create=True), patch("audio_synth.HAS_SOUNDDEVICE", True):
            audio.check_stream_health()
            self.assertTrue(health.snapshot().audio_failed)
            clock.now = 0.9
            audio.check_stream_health()
            self.assertEqual(0, len(streams))
            for cycle in range(100):
                clock.now = 2.0 * cycle + 1.0
                audio.check_stream_health()
                self.assertEqual(cycle + 1, len(streams))
                self.assertTrue(health.snapshot().audio_failed, "Open alone cannot certify audio")
                audio._stream_callback(out, len(out), None, None)
                self.assertFalse(health.snapshot().audio_failed)
                streams[-1].active = False
                clock.now += 0.1
                audio.check_stream_health()
                self.assertTrue(health.snapshot().audio_failed)
                self.assertEqual(cycle + 1, len(streams))
            audio.stop()
        self.assertTrue(all(s.closed for s in streams))
        self.assertIsNone(audio.stream)
        print("[HE-002 Python] 100 mock audio sessions opened, 100 closed, peak one live session")

    def test_capture_reconnect_keeps_one_worker_and_releases_every_handle(self):
        clock = Clock()
        health = SystemHealth(audio_enabled=False, clock=clock)
        handles = []
        completed = threading.Event()
        frame = np.zeros((32, 32, 3), np.uint8)

        class Capture:
            delivered = False
            closed = False

            def grab(self):
                if self.delivered:
                    clock.now += 0.51
                return not self.delivered

            def retrieve(self):
                self.delivered = True
                return True, frame

            def get(self, property_id):
                return 1.0

            def release(self):
                self.closed = True
                if len(handles) == 100:
                    camera._stop.set()
                    completed.set()

        def open_capture(source):
            self.assertTrue(all(cap.closed for cap in handles))
            handles.append(Capture())
            return handles[-1]

        camera = ThreadedCamera(source=0, health=health, open_capture=open_capture, clock=clock)
        with patch.object(config, "HEALTH_RETRY_SEC", 0.002), patch.object(
            camera.torch_controller, "process_frame", side_effect=lambda image: (image, {})
        ):
            try:
                camera.start()
                owner = camera._thread
                camera.start()
                self.assertIs(owner, camera._thread)
                self.assertTrue(completed.wait(3))
            finally:
                camera.release()
        self.assertFalse(owner.is_alive())
        self.assertEqual(100, camera.read()[1])
        self.assertEqual(100, len(handles))
        self.assertTrue(all(cap.closed for cap in handles))
        print("[HE-002 Python] 100 mock camera reconnects, 100 handles released on one capture worker")

    def test_coast_and_fault_emit_distinct_pcm(self):
        clock = Clock()
        health = SystemHealth(audio_enabled=False, clock=clock)
        audio = SpatialAudioEngine(open_stream=False, health=health, clock=clock)
        out = np.zeros((audio.BLOCK_FRAMES, 2), np.float32)
        self.assertTrue(health.camera_frame(1, 0.0))
        self.assertTrue(health.finish(health.begin(1, 0.0), critical()))
        audio._stream_callback(out, len(out), None, None)
        self.assertGreater(np.max(np.abs(out[:, 1])), 3 * np.max(np.abs(out[:, 0])))
        clock.now = 0.55
        self.assertEqual("STALE_CRITICAL", cue(health.output()))
        clock.now = 0.60
        self.assertEqual("FAULT", cue(health.output()))
        audio._stream_callback(out, len(out), None, None)
        self.assertTrue(np.array_equal(out[:, 0], out[:, 1]))
        self.assertGreater(np.max(np.abs(out)), 0.01)
        health.set_paused(True)
        audio._stream_callback(out, len(out), None, None)
        self.assertFalse(np.any(out))
        print("[HE-002 Python] Production callback emitted localized hazard, then centered fault, then pause silence")


if __name__ == "__main__":
    unittest.main(verbosity=2)
