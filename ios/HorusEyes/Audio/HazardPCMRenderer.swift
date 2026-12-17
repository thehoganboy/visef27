import Foundation
#if SWIFT_PACKAGE
import AudioMailbox
#endif

// The mailbox owns C storage. The render closure retains this owner until it is detached.
final class AudioDecisionMailbox {
    private let storage: OpaquePointer
    init() { storage = he_mailbox_create()! }
    deinit { he_mailbox_destroy(storage) }

    func publish(_ decision: BudgetDecision) {
        var value = HEAudioSnapshot()
        value.pan = decision.pan.isFinite ? max(-1,min(1,decision.pan)) : 0
        value.proximity = decision.proximity.isFinite ? max(0,min(1,decision.proximity)) : 0
        value.ttc = decision.ttc >= 0 ? decision.ttc : .infinity
        value.volume = decision.volumeFactor.isFinite ? max(0,min(1,decision.volumeFactor)) : 1
        value.obstacle_id = Int64(decision.activeObstacleID)
        value.active = decision.isActive && decision.cueMode != "MUTED" ? 1 : 0
        value.critical = decision.threatLevel == "CRITICAL" ? 1 : 0
        value.fault = decision.sensorFault || decision.cueMode == "SYSTEM_FAULT_TONE" ? 1 : 0
        value.blur = decision.cueMode == "ACOUSTIC_BLUR" ? 1 : 0
        he_mailbox_publish(storage,value)
    }
    func rendered() { he_mailbox_progress(storage) }
    var progressCount: UInt64 { he_mailbox_progress_count(storage) }
    func earcon(_ type: Int32) { he_mailbox_earcon(storage,type) }
    func read(into snapshot: inout HEAudioSnapshot) { _ = he_mailbox_read(storage,&snapshot) }
}

// Only the audio render thread owns these DSP registers.
final class HazardPCMRenderer {
    let mailbox: AudioDecisionMailbox
    let sampleRate: Float
    private var state = HEAudioSnapshot()
    private var priorID: Int64 = -1
    private var priorCritical = false
    private var priorFault = false
    private var elapsed: Float = 0
    private var faultTime: Float = 0
    private var earconTime: Float = 0
    private var earconFrequency: Float = 0
    private var earconSequence: UInt64 = 0

    init(mailbox: AudioDecisionMailbox, sampleRate: Float) {
        self.mailbox = mailbox
        self.sampleRate = sampleRate
    }

    // Both app and tests use this exact per-block renderer. No allocation or waiting here.
    func render(left: UnsafeMutablePointer<Float>, right: UnsafeMutablePointer<Float>,
                frames: Int, stride: Int = 1) {
        mailbox.read(into: &state)
        let critical = state.active != 0 && state.critical != 0
        let fault = state.fault != 0 && !critical
        let id = state.active != 0 && !fault ? state.obstacle_id : 0
        if id != priorID || critical != priorCritical || fault != priorFault {
            elapsed = 0
            faultTime = 0
            priorID = id
            priorCritical = critical
            priorFault = fault
        }
        if critical { earconFrequency = 0; earconSequence = state.earcon_sequence }
        else if earconSequence != state.earcon_sequence {
            earconSequence = state.earcon_sequence
            switch state.earcon_type {
            case 1: earconFrequency = Config.earconPauseFreq
            case 2: earconFrequency = Config.earconMuteFreq
            case 3: earconFrequency = Config.earconFlashOnFreq
            case 4: earconFrequency = Config.earconFlashOffFreq
            default: earconFrequency = 0
            }
            earconTime = 0
        }
        let proximity = pow(state.proximity,Config.proximityPower)
        let frequency = Config.freqMin + (Config.freqMax-Config.freqMin) * proximity
        var interval = Config.beepIntervalMax - (Config.beepIntervalMax-0.35) * min(1,proximity/0.70)
        if critical || proximity >= 0.70 {
            let ttcUrgency = state.ttc <= Config.ttcCritical ? 1-state.ttc/Config.ttcCritical : 0
            let urgency = max(ttcUrgency,max(0,min(1,(proximity-0.70)/0.30)))
            interval = 0.35 - (0.35-Config.beepIntervalMin) * urgency
        }
        let pan = state.pan
        let shadow = 1-abs(pan)*(1-pow(10,-Config.ildMaxAttenuationDB/20))
        let gainL = state.volume * (pan > 0 ? shadow : 1)
        let gainR = state.volume * (pan < 0 ? shadow : 1)
        let delay = abs(pan) * Float(Config.maxItdSamples) / sampleRate
        let dt = 1/sampleRate
        for i in 0..<frames {
            var l: Float = 0
            var r: Float = 0
            if fault {
                let cycle = 2*Config.faultToneDuration+Config.faultToneGap
                let position = faultTime.truncatingRemainder(dividingBy: cycle)
                let second = position >= Config.faultToneDuration+Config.faultToneGap
                let t = second ? position-Config.faultToneDuration-Config.faultToneGap : position
                if t < Config.faultToneDuration {
                    let envelope = min(1,t/0.003)*min(1,(Config.faultToneDuration-t)/0.005)
                    let f = second ? Config.faultToneFreqLo : Config.faultToneFreqHi
                    l = 0.35*envelope*sin(2 * .pi*f*t)
                    r = l
                }
                faultTime += dt
            } else if state.active != 0 {
                l = sample(time: elapsed-(pan > 0 ? delay : 0), frequency: frequency) * gainL
                r = sample(time: elapsed-(pan < 0 ? delay : 0), frequency: frequency) * gainR
                elapsed += dt
                if elapsed >= interval { elapsed = 0 }
            }
            if earconFrequency > 0 && !critical {
                if earconTime < Config.earconDuration {
                    let envelope = min(1,earconTime/0.008)*max(0,1-earconTime/Config.earconDuration)
                    let tone = 0.25*envelope*sin(2 * .pi*earconFrequency*earconTime)
                    l += tone; r += tone
                    earconTime += dt
                } else { earconFrequency = 0 }
            }
            left[i*stride] = tanh(l*0.891)
            right[i*stride] = tanh(r*0.891)
        }
    }

    private func sample(time: Float, frequency: Float) -> Float {
        guard time >= 0 && time < Config.beepDuration else { return 0 }
        let envelope = min(1,time/0.003)*min(1,(Config.beepDuration-time)/0.010)
        let angle = 2 * Float.pi*frequency*time
        if state.blur != 0 {
            return (0.30*sin(angle+sin(2 * .pi*Config.blurFmRateHz*time)*0.15) +
                Config.blurSubharmonicGain*sin(angle*0.5))*envelope
        }
        return (0.38*sin(angle)+0.12*sin(2*angle))*envelope
    }
}
