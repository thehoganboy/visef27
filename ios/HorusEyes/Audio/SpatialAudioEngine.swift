import AVFoundation
import Combine
import Foundation
import QuartzCore
import UIKit

final class SpatialAudioEngine: ObservableObject {
    private struct RenderInput {
        var warning: WarningCueRequest?
        var expires = 0.0
        var earcon: Float?
    }

    private let engine = AVAudioEngine()
    private let lock = NSLock()
    private var input = RenderInput()
    private var telemetry = WarningCueScheduler.Telemetry()
    private var node: AVAudioSourceNode?
    private let haptics = UIImpactFeedbackGenerator(style: .medium)

    private func configure() -> Bool {
        if node != nil { return true }
        let hardwareRate = engine.outputNode.outputFormat(forBus: 0).sampleRate
        let rate = hardwareRate > 8000 ? hardwareRate : 48_000
        guard let format = AVAudioFormat(standardFormatWithSampleRate: rate, channels: 2) else { return false }
        let sampleDuration = 1 / rate
        var scheduler = WarningCueScheduler()
        var earconFrequency: Float?
        var earconBegan = 0.0
        var previousEnd = 0.0
        let source = AVAudioSourceNode(format: format) { [weak self] _, stamp, count, buffers in
            let channels = UnsafeMutableAudioBufferListPointer(buffers)
            for channel in channels {
                channel.mData?.initializeMemory(as: UInt8.self, repeating: 0, count: Int(channel.mDataByteSize))
            }
            guard let self, channels.count == 2,
                  let left = channels[0].mData?.assumingMemoryBound(to: Float.self),
                  let right = channels[1].mData?.assumingMemoryBound(to: Float.self) else { return noErr }
            let clock = stamp.pointee.mFlags.contains(.hostTimeValid)
                ? AVAudioTime.seconds(forHostTime: stamp.pointee.mHostTime) : CACurrentMediaTime()
            let start = max(clock, previousEnd)
            let end = start + Double(count) * sampleDuration
            previousEnd = end

            // A contended callback renders silence. It never waits for camera or UI work.
            var input = RenderInput()
            if self.lock.try() {
                input = self.input
                self.input.earcon = nil
                self.lock.unlock()
            }
            let request = start < input.expires ? input.warning : nil
            scheduler.advance(at: start, request: request)
            if request != nil { earconFrequency = nil }
            else if let frequency = input.earcon {
                earconFrequency = frequency
                earconBegan = start
            }
            var renderedFrames = 0
            for i in 0..<Int(count) {
                let time = start + Double(i) * sampleDuration
                if let cue = scheduler.cue, time < scheduler.ends, time < input.expires {
                    let elapsed = time - scheduler.began
                    let envelope = Float(max(0, min(1, (elapsed + sampleDuration) / 0.003,
                                                     (scheduler.ends - time) / 0.010)))
                    let frequency = cue.mode == 2 && elapsed >= 0.08 ? Config.faultToneFreqLo : cue.frequency
                    let phase = Float(2 * Double.pi * Double(frequency) * elapsed)
                    let shift = Float(2 * Double.pi) * frequency * 0.0006 * abs(cue.pan)
                    let shadow = pow(Float(10), -Config.ildMaxAttenuationDB * abs(cue.pan) / 20)
                    func sample(_ phase: Float, gain: Float) -> Float {
                        let signal = cue.mode == 1 ? sin(phase) * 0.30 + sin(phase * 0.5) * 0.09
                            : sin(phase) * 0.38 + sin(phase * 2) * 0.12
                        return tanh(signal * gain * cue.gain * envelope * 0.891)
                    }
                    left[i] = sample(phase - (cue.pan > 0 ? shift : 0), gain: cue.pan > 0 ? shadow : 1)
                    right[i] = sample(phase - (cue.pan < 0 ? shift : 0), gain: cue.pan < 0 ? shadow : 1)
                    if envelope > 0 && cue.gain > 0 { renderedFrames += 1 }
                } else if let frequency = earconFrequency {
                    let elapsed = time - earconBegan
                    let length = Double(Config.earconDuration)
                    if elapsed < length {
                        let phase = Float(2 * Double.pi * Double(frequency) * elapsed)
                        let gain = Float(min(1, elapsed / 0.01) * (1 - elapsed / length)) * 0.25
                        left[i] = gain * sin(phase)
                        right[i] = left[i]
                    } else { earconFrequency = nil }
                }
            }
            if renderedFrames > 0 {
                scheduler.rendered(from: start, to: start + Double(renderedFrames) * sampleDuration)
            }
            let snapshot = scheduler.snapshot(at: end)
            if self.lock.try() {
                self.telemetry = snapshot
                self.lock.unlock()
            }
            return noErr
        }
        engine.attach(source)
        engine.connect(source, to: engine.mainMixerNode, format: format)
        node = source
        return true
    }

    func start() {
        guard !engine.isRunning else { return }
        do {
            try AVAudioSession.sharedInstance().setActive(true)
            if configure() { try engine.start() }
        } catch {
            print("[VAMPIOR] Audio startup failed: \(error.localizedDescription)")
        }
    }

    func stop() {
        lock.lock()
        input = RenderInput()
        lock.unlock()
        if engine.isRunning { engine.stop() }
        try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
    }

    func update(decision: BudgetDecision) {
        lock.lock()
        defer { lock.unlock() }
        input.warning = decision.renderRequest
        input.expires = CACurrentMediaTime() + 0.75
    }

    func metrics() -> WarningCueScheduler.Telemetry {
        lock.lock()
        defer { lock.unlock() }
        return telemetry
    }

    func playEarcon(type: String) {
        let frequency: Float
        switch type {
        case "PAUSE": frequency = Config.earconPauseFreq
        case "MUTE": frequency = Config.earconMuteFreq
        case "FLASH_ON": frequency = Config.earconFlashOnFreq
        case "FLASH_OFF": frequency = Config.earconFlashOffFreq
        default: return
        }
        lock.lock()
        input.earcon = frequency
        lock.unlock()
        haptics.impactOccurred()
    }
}
