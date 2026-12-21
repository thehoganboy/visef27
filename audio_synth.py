"""
HorusEyes 2.0 - Non-Blocking DSP Spatial Audio Synthesizer (Hardened)
================================================================================
Engine phát âm thanh không gian 3D Binaural phi khối:
  1. Atomic reference swap thay thế threading.Lock trong callback (chống priority inversion).
  2. NaN/Inf guard cho mọi biến trạng thái đệ quy.
  3. Constant-Power Panning + ILD head shadow max -18dB.
  4. Dual-Tone FM Warble cho ACOUSTIC_BLUR (xuyên tiếng ồn môi trường).
  5. Soft-Knee Peak Limiter tại -1.0 dBFS (np.tanh) bảo vệ thính giác.
  6. System Fault Tone (440→330Hz) cho camera hang / 0-Lux blind.
  7. Auditory Earcons cho xác nhận thao tác (Pause/Mute/Flash).
  8. Auto-restart stream khi driver âm thanh ngắt kết nối.
================================================================================
"""

import math
import threading
import time
from dataclasses import dataclass, replace
import numpy as np

try:
    import sounddevice as sd
    HAS_SOUNDDEVICE = True
except Exception:
    HAS_SOUNDDEVICE = False

import config
from auditory_schedule import evidence_fresh
from auditory_budget import BudgetDecision


# Immutable state tuple cho atomic reference swap
@dataclass(frozen=True, slots=True)
class _AudioState:
    pan: float = 0.0
    proximity: float = 0.0
    freq: float = 350.0
    active: bool = False
    volume_factor: float = 1.0
    cue_mode: str = "SHARP_PING"
    ttc: float = math.inf
    fault_mode: str = "NONE"
    critical: bool = False
    active_obstacle_id: int = 0
    sensor_fault: bool = False
    adaptive_eligible: bool = False
    distance_cm: float = math.nan
    physical_threat: str = "UNKNOWN"
    evidence_state: str = "UNVERIFIED"
    warning_evidence_at: float = math.nan


def _safe_float(val, default=0.0):
    """Kiểm tra và trả về giá trị float an toàn, reset nếu NaN/Inf."""
    if not np.isfinite(val):
        return default
    return float(val)


class SpatialAudioEngine:
    """
    Engine tổng hợp âm thanh không gian 3D Binaural non-blocking.
    Sử dụng atomic reference swap thay vì Lock trong callback.
    """

    BLOCK_FRAMES = min(config.AUDIO_BLOCKSIZE, config.AUDIO_SAMPLE_RATE // 100)

    def __init__(self, *, open_stream=True, health=None, clock=time.monotonic, research_adaptive=None):
        from auditory_schedule import WarningCadence
        self.cadence=WarningCadence(config.AUDIO_SAMPLE_RATE,config.AUDIO_ADAPTIVE_RESEARCH if research_adaptive is None else research_adaptive)
        self._bus_l=np.zeros(4096,np.float32);self._bus_r=np.zeros(4096,np.float32)
        self._render_category=0
        self._render_state = None
        self.schedule_snapshot = None
        self._schedule_snapshot_at = config.AUDIO_SAMPLE_RATE
        self.has_hardware = False
        self.stream = None
        self.health = health
        self._clock = clock
        self._last_callback = None
        self._retry_at = -math.inf
        self._driver_failed = False
        self._stop = threading.Event()
        self._worker = None
        self._lifecycle = threading.Lock()

        # Atomic state reference — trao đổi bằng gán tuple/object (GIL-safe)
        self._state = _AudioState()

        # Trạng thái làm mịn liên tục giữa các khối
        self._curr_freq    = float(config.FREQ_MIN)
        self._curr_gain_l  = 0.0
        self._curr_gain_r  = 0.0
        self._curr_delay_l = 0.0
        self._curr_delay_r = 0.0

        # Phase accumulator liên tục
        self._phase = 0.0
        self._fm_phase = 0.0  # Phase cho FM warble

        # Bộ đếm nhịp beep
        self._beep_timer = 0.0
        self._beep_on    = False
        self._playback_key = None

        # Fault tone state
        self._fault_phase = 0.0
        self._fault_timer = 0.0
        self._fault_pulse_idx = 0

        # Earcon state
        self._earcon_timer = 0.0
        self._earcon_freq = 0.0
        self._earcon_active = False

        # 3D Binaural Buffer & Filter States
        self._history_buf = np.zeros(config.MAX_ITD_SAMPLES, dtype=np.float32)
        self._lp_state_l  = 0.0
        self._lp_state_r  = 0.0

        if open_stream:
            self._init_stream()

    def _init_stream(self):
        """Khởi tạo stream âm thanh phần cứng với xử lý ngoại lệ an toàn."""
        if not HAS_SOUNDDEVICE:
            print("[Audio] Canh bao: sounddevice chua cai dat. Chay o che do im lang.")
            return

        try:
            self.stream = sd.OutputStream(
                samplerate=config.AUDIO_SAMPLE_RATE,
                channels=config.AUDIO_CHANNELS,
                blocksize=self.BLOCK_FRAMES,
                latency="low",
                dtype="float32",
                callback=self._stream_callback,
            )
            self.has_hardware = True
        except Exception as e:
            print(f"[Audio] Canh bao: Khong the mo thiet bi am thanh ({e}). Chay che do im lang.")
            self.has_hardware = False

    def _stream_callback(self, outdata, frames, time_info, status):
        try:
            if self.health is not None:
                self.update_state(self.health.output())
            self._audio_callback(outdata, frames, time_info, status)
            self._last_callback = self._clock()
            if self.health is not None:
                self.health.audio_progress()
        except Exception:
            outdata.fill(0)
            self._driver_failed = True
            if self.health is not None:
                self.health.audio_failure()
            raise

    def _close_stream(self):
        if self.stream is not None:
            self.stream.close()
            self.stream = None
        self.has_hardware = False

    def check_stream_health(self):
        """One maintenance step. The owner thread alone opens, closes and retries."""
        now = self._clock()
        try:
            active = self.stream is not None and self.stream.active and not self._driver_failed
        except Exception:
            active = False
        if active and self._last_callback is not None and now < self._last_callback + config.HEALTH_DEADLINE_SEC:
            return
        if self.health is not None:
            self.health.audio_failure()
        if now < self._retry_at or self._stop.is_set():
            return
        self._retry_at = now + config.HEALTH_RETRY_SEC
        try:
            self._close_stream()
            self._init_stream()
            if self.stream is not None:
                self._driver_failed = False
                self._last_callback = self._clock()  # allowance to start callbacks, not a health heartbeat
                self.stream.start()
        except Exception as error:
            self._driver_failed = True
            self.has_hardware = False
            print(f"[Audio] {error}")
        finally:
            # A slow driver call must not cause an immediate retry on return.
            self._retry_at = self._clock() + config.HEALTH_RETRY_SEC

    def _supervise(self):
        try:
            while not self._stop.is_set():
                self.check_stream_health()
                self._stop.wait(config.HEALTH_CHECK_SEC)
        finally:
            try:
                self._close_stream()
            except Exception as error:
                print(f"[Audio] {error}")

    def start(self):
        with self._lifecycle:
            if self._worker is None or not self._worker.is_alive():
                self._stop.clear()
                self._worker = threading.Thread(target=self._supervise, name="AudioSupervisor", daemon=True)
                self._worker.start()

    def stop(self):
        with self._lifecycle:
            self._stop.set()
            worker = self._worker
            if worker is None:
                try:
                    self._close_stream()
                except Exception as error:
                    print(f"[Audio] {error}")
                return
        worker.join(timeout=1.5)

    def update_decision(self, decision: BudgetDecision):
        """Cập nhật trạng thái âm học từ Auditory Budget Manager."""
        self.update_state(decision)

    def update_state(self, decision: BudgetDecision):
        """Atomic state update — thread-safe qua GIL reference swap."""
        proximity = max(0.0, min(1.0, _safe_float(decision.proximity)))
        effective_prox = proximity ** config.PROXIMITY_POWER
        freq = float(config.FREQ_MIN + (config.FREQ_MAX - config.FREQ_MIN) * effective_prox)

        self._state = _AudioState(
            pan=float(decision.pan),
            proximity=effective_prox,
            freq=freq,
            active=decision.is_active and decision.cue_mode != "MUTED",
            volume_factor=float(decision.volume_factor),
            cue_mode=str(decision.cue_mode),
            ttc=float(decision.ttc),
            fault_mode=self._state.fault_mode,
            critical=decision.threat_level == "CRITICAL",
            active_obstacle_id=decision.active_obstacle_id,
            sensor_fault=decision.sensor_fault,
            adaptive_eligible=__import__('auditory_schedule').adaptive_eligible(decision),
            distance_cm=decision.dist_cm,physical_threat=decision.threat_level,evidence_state=decision.evidence_state,
            warning_evidence_at=_safe_float(decision.hazard_evidence.get("frame_timestamp_s"),math.nan) if isinstance(decision.hazard_evidence.get("frame_timestamp_s"),(int,float,np.number)) else math.nan,
        )

    def set_fault_mode(self, mode: str):
        """Đặt chế độ âm báo lỗi: 'SYSTEM_FAULT' hoặc 'NONE'."""
        self._state = replace(self._state, fault_mode=mode)

    def play_earcon(self, earcon_type: str):
        """Kích hoạt earcon xác nhận thao tác. earcon_type: 'PAUSE','MUTE','FLASH_ON','FLASH_OFF'."""
        freq_map = {
            "PAUSE": config.EARCON_PAUSE_FREQ,
            "MUTE": config.EARCON_MUTE_FREQ,
            "FLASH_ON": config.EARCON_FLASH_ON_FREQ,
            "FLASH_OFF": config.EARCON_FLASH_OFF_FREQ,
        }
        self._earcon_freq = freq_map.get(earcon_type, 600.0)
        self._earcon_timer = 0.0
        self._earcon_active = True

    def get_current_beep_interval(self) -> float:
        """Truy vấn chu kỳ nhịp bíp hiện tại phục vụ kiểm thử."""
        state = self._state  # Atomic read
        if not state.active:
            return float("inf")

        return self._beep_interval(state.proximity, state.ttc, state.critical)

    @staticmethod
    def _beep_interval(prox, ttc, critical):
        if critical or prox >= 0.70 or ttc <= config.TTC_CRITICAL:
            t = max(0.0, min(1.0, (prox - 0.70) / 0.30))
            if ttc <= config.TTC_CRITICAL:
                t = max(t, 1.0 - (ttc / config.TTC_CRITICAL))
            return max(config.BEEP_INTERVAL_MIN, 0.35 - (0.35 - config.BEEP_INTERVAL_MIN) * t)
        else:
            t = max(0.0, min(1.0, prox / 0.70))
            return max(config.BEEP_INTERVAL_MIN, config.BEEP_INTERVAL_MAX - (config.BEEP_INTERVAL_MAX - 0.35) * t)

    def is_sound_active(self) -> bool:
        """Kiểm tra âm thanh có đang ở trạng thái active không."""
        return self._state.active

    def _audio_callback(self, outdata: np.ndarray, frames: int, time_info, status):
        for offset in range(0,frames,len(self._bus_l)):
            n=min(len(self._bus_l),frames-offset)
            self._bus_l[:n].fill(0);self._bus_r[:n].fill(0)
            output=outdata[offset:offset+n]
            self._render_pcm(output,n,time_info,status)
            self.cadence.record(output[:,0],output[:,1],self._bus_l[:n],self._bus_r[:n],self._render_category)
            if self.cadence.frames>=self._schedule_snapshot_at:
                self.schedule_snapshot=(self.cadence.frames,tuple(self.cadence.sums),self.cadence.baseline_interval,
                    self.cadence.scheduled_interval,self.cadence.reason,self.cadence.override,self._render_state,self._render_monotonic)
                self._schedule_snapshot_at=self.cadence.frames+config.AUDIO_SAMPLE_RATE

    def _render_pcm(self, outdata: np.ndarray, frames: int, time_info, status):
        """
        Callback thời gian thực — PortAudio C thread.
        KHÔNG dùng threading.Lock (chống priority inversion).
        Sử dụng atomic reference read trên _state.
        """
        if status:
            pass

        # ── NaN/Inf guard cho tất cả trạng thái đệ quy ──
        self._phase = _safe_float(self._phase, 0.0)
        self._fm_phase = _safe_float(self._fm_phase, 0.0)
        self._lp_state_l = _safe_float(self._lp_state_l, 0.0)
        self._lp_state_r = _safe_float(self._lp_state_r, 0.0)
        self._curr_freq = _safe_float(self._curr_freq, config.FREQ_MIN)
        self._curr_gain_l = _safe_float(self._curr_gain_l, 0.0)
        self._curr_gain_r = _safe_float(self._curr_gain_r, 0.0)

        # Atomic state read (GIL-safe, no lock needed)
        state = self._state
        self._render_state=state
        self._render_monotonic=self._clock()
        critical = state.active and state.critical
        fault = (state.fault_mode == "SYSTEM_FAULT" or state.sensor_fault) and not critical
        hazard = state.active and not fault
        self._render_category=4 if fault else 2 if critical else 1 if hazard else 0
        scheduled_interval=self.cadence.interval((2*config.FAULT_TONE_DURATION+config.FAULT_TONE_GAP) if fault else self._beep_interval(state.proximity,state.ttc,critical) if hazard else 0.0,
            state.active_obstacle_id if hazard else 0,state.adaptive_eligible and evidence_fresh(state.warning_evidence_at,self._render_monotonic),critical,fault,state.distance_cm,state.ttc)
        playback_key = (hazard, state.active_obstacle_id if hazard else 0, critical and hazard, fault)
        if playback_key != self._playback_key:
            self._playback_key = playback_key
            self._beep_timer = 0.0
            self._beep_on = hazard
            self._fault_timer = 0.0
            self._curr_gain_l = self._curr_gain_r = 0.0
            self._curr_freq = _safe_float(state.freq, config.FREQ_MIN)
            self._history_buf.fill(0.0)
            self._lp_state_l = self._lp_state_r = 0.0
        if critical:
            self._earcon_active = False

        # ── Earcon overlay ──
        earcon_signal = np.zeros(frames, dtype=np.float32)
        if self._earcon_active:
            spf = 1.0 / config.AUDIO_SAMPLE_RATE
            for i in range(frames):
                self._earcon_timer += spf
                if self._earcon_timer < config.EARCON_DURATION:
                    t_env = self._earcon_timer / config.EARCON_DURATION
                    env = min(1.0, t_env * 10.0) * max(0.0, 1.0 - t_env)  # quick attack, fade out
                    earcon_signal[i] = 0.25 * env * math.sin(2.0 * math.pi * self._earcon_freq * self._earcon_timer)
                else:
                    self._earcon_active = False
                    break

        # ── System Fault Tone (440→330Hz dual pulse) ──
        if fault:
            spf = 1.0 / config.AUDIO_SAMPLE_RATE
            fault_signal = np.zeros(frames, dtype=np.float32)
            for i in range(frames):
                self._fault_timer += spf
                dur = config.FAULT_TONE_DURATION
                gap = config.FAULT_TONE_GAP
                cycle = 2 * dur + gap
                pos = self._fault_timer % cycle
                if pos < dur:
                    # Xung 1: 440Hz
                    env = min(1.0, pos / 0.003) * min(1.0, (dur - pos) / 0.005)
                    fault_signal[i] = 0.35 * env * math.sin(2.0 * math.pi * config.FAULT_TONE_FREQ_HI * pos)
                elif pos < dur + gap:
                    fault_signal[i] = 0.0
                else:
                    # Xung 2: 330Hz
                    pos2 = pos - dur - gap
                    env = min(1.0, pos2 / 0.003) * min(1.0, (dur - pos2) / 0.005)
                    fault_signal[i] = 0.35 * env * math.sin(2.0 * math.pi * config.FAULT_TONE_FREQ_LO * pos2)

            # Phát fault tone ra cả 2 tai, cộng earcon
            np.tanh(fault_signal*0.891,out=self._bus_l[:frames]);self._bus_r[:frames]=self._bus_l[:frames]
            combined = fault_signal + earcon_signal
            # Peak limiter
            combined = np.tanh(combined * 0.891)  # -1.0 dBFS ≈ 0.891 linear
            outdata[:, 0] = combined
            outdata[:, 1] = combined
            return

        # ── Nếu không active và gain đã tắt hết → im lặng ──
        if not state.active and not self._earcon_active and not np.any(earcon_signal):
            self._curr_gain_l = self._curr_gain_r = 0.0
            outdata.fill(0.0)
            return

        t_pan = _safe_float(state.pan, 0.0)
        t_pan = max(-1.0, min(1.0, t_pan))
        t_prox = _safe_float(state.proximity, 0.0)
        t_prox = max(0.0, min(1.0, t_prox))
        t_freq = _safe_float(state.freq, config.FREQ_MIN)
        t_freq = max(100.0, min(4000.0, t_freq))
        t_active = bool(state.active)
        t_vol = _safe_float(state.volume_factor, 1.0)
        t_vol = max(0.0, min(1.0, t_vol))
        cue_mode = state.cue_mode
        ttc = _safe_float(state.ttc, float("inf"))

        # ── 1. Tính chu kỳ nhịp beep ──
        beep_interval = scheduled_interval

        # ── 2. Constant-Power Panning + ILD ──
        # Tại trung tâm (p=0): cả 2 tai = 1.0 (0dB) — vật ngay trước mặt nghe rõ nhất
        # Khi lệch: tai gần = 1.0, tai xa suy giảm tối đa -18dB
        half_pi = math.pi / 2.0
        theta = (t_pan + 1.0) / 2.0 * half_pi  # 0 = full left, π/2 = full right

        # Constant-power base gains
        gain_l_base = math.cos(theta)
        gain_r_base = math.sin(theta)

        # ILD: tai xa suy giảm, tai gần giữ = 1.0
        max_atten_linear = 10.0 ** (-config.ILD_MAX_ATTENUATION_DB / 20.0)  # ~0.126 for -18dB
        if t_pan < 0:
            # Âm lệch trái: tai trái gần (giữ 1.0), tai phải xa (suy giảm)
            shadow = max(max_atten_linear, 1.0 - abs(t_pan) * (1.0 - max_atten_linear))
            target_gain_l = float(1.0 * t_vol) if t_active else 0.0
            target_gain_r = float(shadow * t_vol) if t_active else 0.0
        elif t_pan > 0:
            shadow = max(max_atten_linear, 1.0 - abs(t_pan) * (1.0 - max_atten_linear))
            target_gain_l = float(shadow * t_vol) if t_active else 0.0
            target_gain_r = float(1.0 * t_vol) if t_active else 0.0
        else:
            # Trung tâm: cả 2 tai = 1.0
            target_gain_l = float(1.0 * t_vol) if t_active else 0.0
            target_gain_r = float(1.0 * t_vol) if t_active else 0.0

        # ── 3. ITD Targets ──
        if t_pan < 0:
            target_delay_l = 0.0
            target_delay_r = float(abs(t_pan) * config.MAX_ITD_SAMPLES)
        else:
            target_delay_l = float(t_pan * config.MAX_ITD_SAMPLES)
            target_delay_r = 0.0

        # ── 4. Per-Sample Linear Interpolation (chống Zipper Noise) ──
        freq_ramp = np.linspace(self._curr_freq, t_freq, frames, dtype=np.float32)
        gain_l_ramp = np.linspace(self._curr_gain_l, target_gain_l, frames, dtype=np.float32)
        gain_r_ramp = np.linspace(self._curr_gain_r, target_gain_r, frames, dtype=np.float32)

        self._curr_freq = t_freq
        self._curr_gain_l = target_gain_l
        self._curr_gain_r = target_gain_r

        delay_l = int(round(target_delay_l))
        delay_r = int(round(target_delay_r))

        # ── 5. Phase Accumulation ──
        phase_deltas = (2.0 * np.pi * freq_ramp / config.AUDIO_SAMPLE_RATE).astype(np.float32)
        phase_accum = self._phase + np.cumsum(phase_deltas)
        self._phase = float(phase_accum[-1] % (2.0 * np.pi))

        if cue_mode == "SHARP_PING":
            # Sóng sin cơ bản + hài bậc 2
            tone = (0.38 * np.sin(phase_accum) + 0.12 * np.sin(2.0 * phase_accum)).astype(np.float32)
        else:
            # ── ACOUSTIC_BLUR: Dual-Tone FM Warble + Sub-harmonic Shimmer ──
            # FM modulation: freq ± 35Hz at 18Hz rate
            fm_deltas = (2.0 * np.pi * config.BLUR_FM_RATE_HZ / config.AUDIO_SAMPLE_RATE)
            fm_phase_arr = self._fm_phase + np.arange(frames, dtype=np.float32) * fm_deltas
            self._fm_phase = float(fm_phase_arr[-1] % (2.0 * np.pi))

            fm_mod = config.BLUR_FM_DEVIATION_HZ * np.sin(fm_phase_arr)
            # Carrier với FM
            inst_freq = freq_ramp + fm_mod
            inst_phase_deltas = (2.0 * np.pi * inst_freq / config.AUDIO_SAMPLE_RATE).astype(np.float32)
            fm_phase_accum = self._phase + np.cumsum(inst_phase_deltas)

            carrier = 0.30 * np.sin(fm_phase_accum)
            # Sub-harmonic shimmer (hài bậc 2)
            shimmer = config.BLUR_SUBHARMONIC_GAIN * np.sin(0.5 * fm_phase_accum)
            tone = (carrier + shimmer).astype(np.float32)

        # ── 6. Beep Envelope (Attack 3ms / Release 10ms) ──
        envelope = np.zeros(frames, dtype=np.float32)
        current_timer = self._beep_timer
        current_on = self._beep_on
        samples_per_frame = 1.0 / config.AUDIO_SAMPLE_RATE
        attack_dur = 0.003
        release_dur = 0.010
        beep_dur = config.BEEP_DURATION

        for i in range(frames):
            current_timer += samples_per_frame
            if current_on:
                elapsed = current_timer
                if elapsed >= beep_dur:
                    current_on = False
                    current_timer = 0.0
                    envelope[i] = 0.0
                else:
                    if elapsed < attack_dur:
                        envelope[i] = elapsed / attack_dur
                    elif elapsed > (beep_dur - release_dur):
                        envelope[i] = (beep_dur - elapsed) / release_dur
                    else:
                        envelope[i] = 1.0
            else:
                silence_dur = max(0.01, beep_interval - beep_dur)
                if current_timer >= silence_dur:
                    current_on = True
                    current_timer = 0.0
                envelope[i] = 0.0

        self._beep_timer = _safe_float(current_timer, 0.0)
        self._beep_on = current_on

        shaped = tone * envelope

        # ── 7. ITD delay & ILD gain ramp ──
        extended = np.concatenate([self._history_buf, shaped])
        self._history_buf = extended[-config.MAX_ITD_SAMPLES:].copy()

        ch_l = (extended[config.MAX_ITD_SAMPLES - delay_l : config.MAX_ITD_SAMPLES - delay_l + frames] * gain_l_ramp).astype(np.float32)
        ch_r = (extended[config.MAX_ITD_SAMPLES - delay_r : config.MAX_ITD_SAMPLES - delay_r + frames] * gain_r_ramp).astype(np.float32)

        # ── 8. Head Shadow LPF ──
        if t_pan < -0.15:
            shadow_coeff = 0.50 * abs(t_pan)
            lp_r = np.empty_like(ch_r)
            s = _safe_float(self._lp_state_r, 0.0)
            for i in range(frames):
                s = (1.0 - shadow_coeff) * ch_r[i] + shadow_coeff * s
                lp_r[i] = s
            self._lp_state_r = _safe_float(s, 0.0)
            ch_r = lp_r
        elif t_pan > 0.15:
            shadow_coeff = 0.50 * t_pan
            lp_l = np.empty_like(ch_l)
            s = _safe_float(self._lp_state_l, 0.0)
            for i in range(frames):
                s = (1.0 - shadow_coeff) * ch_l[i] + shadow_coeff * s
                lp_l[i] = s
            self._lp_state_l = _safe_float(s, 0.0)
            ch_l = lp_l

        bus_gain=10.0 ** (config.PEAK_LIMITER_THRESHOLD_DBFS/20.0)
        np.divide(ch_l,bus_gain,out=self._bus_l[:frames]);np.tanh(self._bus_l[:frames],out=self._bus_l[:frames]);self._bus_l[:frames]*=bus_gain
        np.divide(ch_r,bus_gain,out=self._bus_r[:frames]);np.tanh(self._bus_r[:frames],out=self._bus_r[:frames]);self._bus_r[:frames]*=bus_gain
        # ── 9. Cộng earcon overlay ──
        ch_l = ch_l + earcon_signal
        ch_r = ch_r + earcon_signal

        # ── 10. Soft-Knee Peak Limiter tại -1.0 dBFS (np.tanh) ──
        # -1.0 dBFS ≈ 0.891 linear amplitude
        limiter_gain = 10.0 ** (config.PEAK_LIMITER_THRESHOLD_DBFS / 20.0)
        ch_l = np.nan_to_num(ch_l, nan=0.0, posinf=limiter_gain, neginf=-limiter_gain)
        ch_r = np.nan_to_num(ch_r, nan=0.0, posinf=limiter_gain, neginf=-limiter_gain)
        ch_l = np.tanh(ch_l / limiter_gain) * limiter_gain
        ch_r = np.tanh(ch_r / limiter_gain) * limiter_gain

        outdata[:, 0] = ch_l
        outdata[:, 1] = ch_r
