"""
HorusEyes 2.0 - Main Orchestrator Pipeline (Hardened)
================================================================================
Đề tài NCKH KHKT (ViSEF):
"Khung điều phối ngân sách thính giác nhận thức độ bất định phục vụ
hỗ trợ tránh va chạm thời gian thực tại biên" (HorusEyes 2.0).

Cứng hóa toàn diện:
  1. Loại bỏ cv2.flip(frame, 1) trên đầu vào Depth: Camera hướng ra thế giới thực
     (bên trái ảnh = bên trái thực tế), hỗ trợ --mirror-display riêng cho laptop testing.
  2. Zero-latency Threaded Camera Grabber tích hợp AutoTorch, Frame ID, Watchdog is_healthy().
  3. Báo lỗi hệ thống SYSTEM_FAULT_TONE (440Hz -> 330Hz) khi camera mất kết nối hoặc 0-Lux blind.
  4. Auditory Earcons xác nhận thao tác (Pause/Resume, Mute/Unmute, Flash On/Off).
  5. Định kỳ kiểm tra stream.active để tự động khôi phục driver âm thanh.
  6. Passthrough frame_id & ae_settle_counter vào Kinematics Engine.
================================================================================
"""

import sys
import time
import threading
import argparse
from dataclasses import replace
import cv2
import numpy as np

# Hỗ trợ in tiếng Việt trên console Windows
if hasattr(sys.stdout, 'reconfigure'):
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass

import config
from video_capture import ThreadedCamera
from depth_engine import DepthEstimator, inference_health_error
from motion_ttc import KinematicsEngine
from auditory_budget import AuditoryBudgetManager
from audio_synth import SpatialAudioEngine
from telemetry_gui import TelemetryHUD
from system_health import SystemHealth, Phase


def process_detection(obs_res, timestamp, kinematics_engine, budget_manager, audio_engine=None,
                      *, frame_id=None, ae_settle_counter=0, muted=False, measurement_timestamp=None,
                      measurement_timestamp_basis="CALLER_SUPPLIED_UNVERIFIED"):
    kinematics = kinematics_engine.compute(obs_res, timestamp, frame_id, ae_settle_counter,
        measurement_timestamp=measurement_timestamp,measurement_timestamp_basis=measurement_timestamp_basis)
    decision = budget_manager.coordinate(obs_res, kinematics)
    if audio_engine is not None:
        audio_engine.update_decision(replace(decision, is_active=False, cue_mode="MUTED") if muted else decision)
    return kinematics, decision


def parse_args():
    parser = argparse.ArgumentParser(
        description="HorusEyes 2.0 — Auditory Budget Collision Avoidance (ViSEF)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Ví dụ sử dụng:
  python main.py                                       # Webcam mặc định (tự dò index 0, 1, 2)
  python main.py --source 0                            # Webcam index 0
  python main.py --source 1                            # Camera USB index 1 (DroidCam USB)
  python main.py --source http://192.168.1.5:8080/video  # IP Camera (điện thoại Wi-Fi)
  python main.py --mirror-display                      # Lật gương GUI (khi test bằng webcam trước laptop)
  python main.py --no-audio                            # Chế độ kiểm thử hình ảnh không âm thanh
        """,
    )
    parser.add_argument(
        "--source", "-s",
        type=str,
        default=None,
        help="Nguồn video: camera index (0, 1, 2) hoặc URL (http/rtsp). Mặc định: tự động dò tìm.",
    )
    parser.add_argument(
        "--device", "-d",
        type=str,
        default=None,
        help="Thiết bị tính toán: 'cuda' hoặc 'cpu' (mặc định: tự động phát hiện).",
    )
    parser.add_argument(
        "--mirror-display",
        action="store_true",
        help="Lật gương màn hình hiển thị GUI (phù hợp khi người nghiên cứu tự kiểm thử bằng webcam mặt trước laptop).",
    )
    parser.add_argument(
        "--no-audio",
        action="store_true",
        help="Vô hiệu hóa âm thanh (chỉ kiểm thử thuật toán thị giác và HUD).",
    )
    parser.add_argument('--research-adaptive-audio',action='store_true',help='Research cadence; requires VERIFIED/current/nonclosing evidence; default OFF.')
    parser.add_argument('--research-time-hysteresis',action='store_true',help='Research monotonic target hysteresis; independent of adaptive cadence; default OFF.')
    parser.add_argument('--audio-scheduling-log',action='store_true',help='Structured telemetry on the UI owner, outside the audio callback.')
    return parser.parse_args()


from model_integrity import DepthConfigurationError


class DesktopInference:
    """One owner for the model and HE-001 tracking state."""

    def __init__(self, camera, health, model_factory, scale, *, time_based=None):
        self.camera = camera
        self.health = health
        self.model_factory = model_factory
        self.scale = scale
        self.time_based = time_based
        self.result = None
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self._run, name="DepthInference", daemon=True)

    def start(self):
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        self.thread.join(timeout=1.5)

    def _run(self):
        model = None
        last_id = None
        generation = None
        while not self.stop_event.is_set():
            if model is None:
                try:
                    model = self.model_factory()
                except DepthConfigurationError as error:
                    self.health.inference_failed(reason=str(error).split(':', 1)[0])
                    print(f"[Inference] {error}. Restart after correcting model configuration.")
                    return
                except Exception as error:
                    self.health.inference_failed()
                    print(f"[Inference] {error}")
                    self.stop_event.wait(config.HEALTH_RETRY_SEC)
                    continue

            frame, frame_id, captured_at, lighting = self.camera.read(after_id=last_id)
            if frame is None:
                self.stop_event.wait(0.01)
                continue
            last_id = frame_id
            ticket = self.health.begin(frame_id, captured_at)
            if ticket is None:
                continue
            try:
                norm, raw = model.infer_depth(frame)
                if not self.health.can_complete(ticket):
                    self.health.finish(ticket)
                    continue
                obs = model.detect_obstacle(
                    norm, raw, scale_factor=self.scale(), lighting_status=lighting,
                    is_zero_lux=lighting.get("is_zero_lux_blind", False), frame_bgr=frame,
                )
                error = inference_health_error(obs)
                if error is not None:
                    self.health.finish(ticket, error=error)
                    continue
                if not self.health.can_complete(ticket):
                    self.health.finish(ticket)
                    continue
                if generation != ticket.generation:
                    kinematics = KinematicsEngine()
                    budget = AuditoryBudgetManager(time_based=self.time_based)
                    generation = ticket.generation
                kin, decision = process_detection(
                    obs, captured_at, kinematics, budget, frame_id=frame_id,
                    ae_settle_counter=lighting.get("ae_settle_counter", 0),
                    measurement_timestamp=lighting.get("measurement_timestamp_s",float("nan")),
                    measurement_timestamp_basis=lighting.get("measurement_timestamp_basis","UNAVAILABLE"),
                )
                if self.health.finish(ticket, decision):
                    self.result = (frame_id, frame, norm, obs, kin, lighting, captured_at)
                else:
                    generation = None
            except Exception as error:
                self.health.finish(ticket, error="INFERENCE_ERROR")
                generation = None
                model = None
                print(f"[Inference] {error}")
                self.stop_event.wait(config.HEALTH_RETRY_SEC)


def _watch_health(health, stopped):
    previous = None
    while not stopped.is_set():
        snapshot = health.snapshot()
        status = (snapshot.phase, snapshot.reasons)
        if status != previous:
            print(f"[Health] {snapshot.phase.value} {' '.join(snapshot.reasons)}".rstrip())
            previous = status
        stopped.wait(config.HEALTH_CHECK_SEC)


def main():
    args = parse_args()
    scale_factor = config.DEFAULT_DIST_SCALE
    paused = False
    muted = False
    health = SystemHealth(audio_enabled=not args.no_audio)
    cam = ThreadedCamera(source=args.source, health=health)
    audio = None if args.no_audio else SpatialAudioEngine(open_stream=False, health=health,research_adaptive=args.research_adaptive_audio)
    inference = DesktopInference(cam, health, lambda: DepthEstimator(device=args.device), lambda: scale_factor,
        time_based=args.research_time_hysteresis)
    stopped = threading.Event()
    watchdog = threading.Thread(target=_watch_health, args=(health, stopped), name="HealthWatchdog", daemon=True)
    window = "HorusEyes 2.0 — Auditory Budget Collision Avoidance (ViSEF)"
    hud = TelemetryHUD()
    last_schedule_frame = None
    previous_frame = None
    previous_torch = False
    fps = 0.0
    cv2.namedWindow(window, cv2.WINDOW_NORMAL)
    print("SPACE: pause/resume | m: mute | [ ] / r: scale | q: quit")
    try:
        watchdog.start()
        cam.start()
        inference.start()
        if audio is not None:
            audio.start()
        while True:
            snapshot = health.snapshot()
            result = inference.result
            telemetry = audio.schedule_snapshot if audio is not None else None
            if args.audio_scheduling_log and telemetry is not None and telemetry[0]!=last_schedule_frame:
                import json
                frames,counts,baseline,scheduled,reason,override,render_state,render_monotonic=telemetry
                last_schedule_frame=frames
                print(json.dumps(dict(monotonic_timestamp_s=render_monotonic,logged_at_monotonic_s=time.monotonic(),track_id=render_state.active_obstacle_id,
                    selected_hazard=render_state.active_obstacle_id,physical_threat=render_state.physical_threat,
                    evidence_status=render_state.evidence_state,baseline_interval_s=baseline,scheduled_interval_s=scheduled,
                    occupancy=dict(zip(('warning','critical','fault','total'),(v/audio.cadence.window for v in counts))),
                    scheduling_reason=reason,safety_override_reason=override,pcm_time_s=frames/config.AUDIO_SAMPLE_RATE,
                    alert_onset_s=None,pcm_onset_s=None,onset_measurement='OFFLINE_PCM_ANALYSIS_ONLY'),allow_nan=False))
            if result is not None and snapshot.frame_key == result[0]:
                _, frame, norm, obs, kin, lighting, captured_at = result
                if previous_frame is not None and captured_at > previous_frame:
                    fps = fps * config.FPS_SMOOTHING + (1.0 - config.FPS_SMOOTHING) / (captured_at - previous_frame)
                previous_frame = captured_at
                torch = lighting.get("torch_active", False)
                if audio is not None and not muted and torch != previous_torch:
                    audio.play_earcon("FLASH_ON" if torch else "FLASH_OFF")
                previous_torch = torch
                canvas = hud.render(
                    frame_rgb=frame, depth_norm=norm, obs_res=obs, kinematics_res=kin,
                    decision=snapshot.decision, fps=fps, latency_ms=(time.monotonic() - captured_at) * 1000,
                    scale_factor=scale_factor, is_paused=paused, is_muted=muted,
                    lighting_status=lighting, mirror_display=args.mirror_display,
                )
            else:
                canvas = np.zeros((240, 820, 3), dtype=np.uint8)
                if snapshot.decision.evidence_state == "STALE":
                    cv2.putText(canvas, "CRITICAL - LAST CONFIRMED", (20, 110),
                                cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 0, 255), 2)
            label = snapshot.phase.value
            if snapshot.reasons:
                label += " | " + ", ".join(snapshot.reasons)
            if muted or args.no_audio:
                label += " | AUDIO MUTED" if muted else " | AUDIO DISABLED"
            cv2.rectangle(canvas, (8, 5), (min(canvas.shape[1] - 1, 800), 37), (20, 20, 20), -1)
            cv2.putText(canvas, label, (20, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.60, (250, 210, 100), 1)
            cv2.imshow(window, canvas)
            key = cv2.waitKey(15) & 0xFF
            if key in (ord('q'), ord('Q'), 27):
                break
            if key in (32, ord('s'), ord('S')):
                paused = not paused
                health.set_paused(paused)
            elif key in (ord('m'), ord('M')):
                muted = not muted
                health.set_muted(muted)
            elif key == ord('['):
                scale_factor = max(0.50, scale_factor - 0.05)
            elif key == ord(']'):
                scale_factor = min(2.00, scale_factor + 0.05)
            elif key in (ord('r'), ord('R')):
                scale_factor = config.DEFAULT_DIST_SCALE
    finally:
        health.set_paused(True)
        stopped.set()
        if audio is not None:
            audio.stop()
        inference.stop()
        cam.release()
        watchdog.join(timeout=config.HEALTH_CHECK_SEC * 2)
        cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
