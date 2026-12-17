package com.horuseyes.app.audio

import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioTrack
import android.os.Build
import android.util.Log
import com.horuseyes.app.Config
import com.horuseyes.app.budget.BudgetDecision
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import java.util.Random
import kotlin.math.PI
import kotlin.math.abs
import kotlin.math.max
import kotlin.math.pow
import kotlin.math.sin
import kotlin.math.tanh

internal interface PcmSink {
    fun write(pcm: ShortArray, offset: Int, samples: Int): Int
    fun discardQueuedPcm()
}

/** A single PCM writer. Check for replacement before every write, including partial writes. */
internal class PcmScheduler(private val sink: PcmSink, private val random: Random = Random()) {
    private data class PlaybackKey(val id: Int = 0, val critical: Boolean = false, val fault: Boolean = false)

    companion object {
        const val BLOCK_FRAMES = Config.SAMPLE_RATE / 100
        private const val STEREO_CHANNELS = 2
        private const val BEEP_FRAMES = Config.SAMPLE_RATE * Config.BEEP_DURATION_MS / 1000
        private const val ATTACK_FRAMES = Config.SAMPLE_RATE * 3 / 1000
        private const val RELEASE_FRAMES = Config.SAMPLE_RATE * 10 / 1000
        private const val FAULT_FRAMES = Config.SAMPLE_RATE * 150 / 1000
        private const val FAULT_GAP_FRAMES = Config.SAMPLE_RATE * 50 / 1000
    }

    @Volatile var decision = BudgetDecision()
    @Volatile var muted = false

    private val pcm = ShortArray(BLOCK_FRAMES * STEREO_CHANNELS)
    private var samplesWritten = pcm.size
    private var playbackKey = PlaybackKey()
    private var position = 0
    private val limiter = 10.0.pow(Config.LIMITER_THRESHOLD_DBFS / 20.0)
    private val minShadow = 10.0.pow(-Config.ILD_MAX_ATTENUATION_DB / 20.0)

    fun writeNextBlock(): Int {
        val current = decision
        val critical = current.isActive && current.threatLevel == "CRITICAL"
        val key = when {
            muted -> PlaybackKey()
            current.sensorFault && !critical -> PlaybackKey(fault = true)
            current.isActive && current.cueMode != "MUTED" -> PlaybackKey(current.activeObstacleId, critical)
            else -> PlaybackKey()
        }
        if (key != playbackKey) {
            sink.discardQueuedPcm()
            playbackKey = key
            samplesWritten = pcm.size
            position = 0
        }
        if (samplesWritten == pcm.size) {
            when {
                key.fault -> renderFault()
                key.id != 0 -> renderHazard(current, key.critical)
                else -> pcm.fill(0)
            }
            samplesWritten = 0
        }

        val written = sink.write(pcm, samplesWritten, pcm.size - samplesWritten)
        if (written > 0) samplesWritten += written
        return written
    }

    private fun renderHazard(decision: BudgetDecision, critical: Boolean) {
        val proximity = (decision.proximity.takeIf(Float::isFinite) ?: 0f).coerceIn(0f, 1f)
            .pow(Config.PROXIMITY_POWER)
        val ttc = decision.ttc
        val ttcUrgency = if (ttc in 0f..Config.TTC_CRITICAL) 1f - ttc / Config.TTC_CRITICAL else 0f
        val interval = if (critical || proximity >= 0.70f || ttcUrgency > 0f) {
            val urgency = max(ttcUrgency, ((proximity - 0.70f) / 0.30f).coerceIn(0f, 1f))
            0.35f - (0.35f - Config.BEEP_MIN) * urgency
        } else {
            Config.BEEP_MAX - (Config.BEEP_MAX - 0.35f) * (proximity / 0.70f)
        }
        val intervalFrames = (Config.SAMPLE_RATE * interval).toInt()
        val freq = Config.BASE_FREQ + (Config.CRITICAL_FREQ - Config.BASE_FREQ) * proximity
        val pan = (decision.pan.takeIf(Float::isFinite) ?: 0f).coerceIn(-1f, 1f)
        val shadow = 1.0 - abs(pan) * (1.0 - minShadow)
        val delay = (abs(pan) * Config.MAX_ITD_SAMPLES).toInt()
        val leftDelay = if (pan > 0f) delay else 0
        val rightDelay = if (pan < 0f) delay else 0
        val volume = (decision.volumeFactor.takeIf(Float::isFinite) ?: 1f).coerceIn(0f, 1f)
        val leftGain = volume * if (pan > 0f) shadow else 1.0
        val rightGain = volume * if (pan < 0f) shadow else 1.0
        val blur = decision.cueMode == "ACOUSTIC_BLUR"

        for (frame in 0 until BLOCK_FRAMES) {
            if (position >= intervalFrames) position = 0
            val left = hazardSample(position - leftDelay, freq, blur)
            val right = if (leftDelay == rightDelay) left else hazardSample(position - rightDelay, freq, blur)
            pcm[frame * 2] = encode(left * leftGain)
            pcm[frame * 2 + 1] = encode(right * rightGain)
            position++
        }
    }

    private fun hazardSample(index: Int, frequency: Float, blur: Boolean): Double {
        if (index !in 0 until BEEP_FRAMES) return 0.0
        val phase = 2.0 * PI * frequency * index / Config.SAMPLE_RATE
        val envelope = minOf(1.0, index.toDouble() / ATTACK_FRAMES, (BEEP_FRAMES - index).toDouble() / RELEASE_FRAMES)
        val wave = if (blur) {
            (sin(phase) + 0.5 * sin(1.35 * phase) + 0.35 * (2.0 * random.nextDouble() - 1.0)) / 1.85
        } else {
            0.70 * sin(phase) + 0.30 * sin(2.0 * phase)
        }
        return wave * envelope
    }

    private fun renderFault() {
        val cycle = 2 * FAULT_FRAMES + FAULT_GAP_FRAMES
        for (frame in 0 until BLOCK_FRAMES) {
            val secondPulse = position >= FAULT_FRAMES + FAULT_GAP_FRAMES
            val index = if (secondPulse) position - FAULT_FRAMES - FAULT_GAP_FRAMES else position
            val frequency = if (secondPulse) Config.FAULT_TONE_FREQ_LO else Config.FAULT_TONE_FREQ_HI
            val sample = if (index < FAULT_FRAMES) {
                val envelope = minOf(1.0, index.toDouble() / ATTACK_FRAMES, (FAULT_FRAMES - index).toDouble() / RELEASE_FRAMES)
                encode(0.35 * envelope * sin(2.0 * PI * frequency * index / Config.SAMPLE_RATE))
            } else {
                0
            }
            pcm[frame * 2] = sample
            pcm[frame * 2 + 1] = sample
            position = (position + 1) % cycle
        }
    }

    private fun encode(sample: Double): Short = (tanh(sample / limiter) * limiter * 32767).toInt().toShort()
}

class SpatialAudioEngine {
    private val scope = CoroutineScope(Dispatchers.IO)
    private var playbackJob: Job? = null

    @Volatile private var currentDecision = BudgetDecision()
    @Volatile private var muted = false

    fun start() {
        if (playbackJob?.isCompleted == false) return
        playbackJob = scope.launch {
            val track = createAudioTrack()
            try {
                track.play()
                val scheduler = PcmScheduler(object : PcmSink {
                    override fun write(pcm: ShortArray, offset: Int, samples: Int): Int =
                        track.write(pcm, offset, samples, AudioTrack.WRITE_NON_BLOCKING)

                    override fun discardQueuedPcm() {
                        track.pause()
                        track.flush()
                        track.play()
                    }
                })
                while (isActive) {
                    scheduler.decision = currentDecision
                    scheduler.muted = muted
                    val written = scheduler.writeNextBlock()
                    if (written < 0) {
                        Log.e("SpatialAudioEngine", "AudioTrack write failed with code " + written)
                        break
                    }
                    if (written == 0) delay(2)
                }
            } finally {
                track.release()
            }
        }
    }

    private fun createAudioTrack(): AudioTrack {
        val minBytes = AudioTrack.getMinBufferSize(
            Config.SAMPLE_RATE, AudioFormat.CHANNEL_OUT_STEREO, AudioFormat.ENCODING_PCM_16BIT
        )
        val twoBlocksBytes = PcmScheduler.BLOCK_FRAMES * 2 * 2 * Short.SIZE_BYTES
        return AudioTrack.Builder()
            .setAudioAttributes(
                AudioAttributes.Builder()
                    .setUsage(AudioAttributes.USAGE_ASSISTANCE_NAVIGATION_GUIDANCE)
                    .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION)
                    .build()
            )
            .setAudioFormat(
                AudioFormat.Builder()
                    .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                    .setSampleRate(Config.SAMPLE_RATE)
                    .setChannelMask(AudioFormat.CHANNEL_OUT_STEREO)
                    .build()
            )
            .setBufferSizeInBytes(max(minBytes, twoBlocksBytes))
            .setTransferMode(AudioTrack.MODE_STREAM)
            .setPerformanceMode(AudioTrack.PERFORMANCE_MODE_LOW_LATENCY)
            .build()
            .also { track ->
                if (Build.VERSION.SDK_INT >= 31) track.setStartThresholdInFrames(PcmScheduler.BLOCK_FRAMES)
            }
    }

    fun updateState(decision: BudgetDecision) {
        currentDecision = decision
    }

    fun setMuted(muted: Boolean) {
        this.muted = muted
    }

    fun isMuted(): Boolean = muted

    fun stop() {
        playbackJob?.cancel()
    }
}
