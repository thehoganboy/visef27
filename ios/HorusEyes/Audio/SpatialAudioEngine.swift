import Foundation
import AVFoundation
import UIKit

final class SpatialAudioEngine: ObservableObject {
    private var engine = AVAudioEngine()
    private let mailbox = AudioDecisionMailbox()
    private var node: AVAudioSourceNode?
    private let owner = DispatchQueue(label: "HorusEyes.AudioOwner")
    private var timer: DispatchSourceTimer?
    private var recovery: AudioRecovery?
    private var observers: [NSObjectProtocol] = []
    private var interrupted = false

    private func setup() {
        guard node == nil else { return }
        let rate = engine.outputNode.outputFormat(forBus: 0).sampleRate
        guard rate > 8000, let format = AVAudioFormat(standardFormatWithSampleRate: rate, channels: 2) else { return }
        let renderer = HazardPCMRenderer(mailbox: mailbox, sampleRate: Float(rate))
        let blockLimit = max(1,Int(rate*Config.pcmBlockDuration))
        let mailbox = self.mailbox
        let source = AVAudioSourceNode { _, timestamp, frameCount, buffers -> OSStatus in
            let stamp = timestamp.pointee
            let at = stamp.mFlags & kAudioTimeStampHostTimeValid != 0 && stamp.mHostTime > 0 ?
                AVAudioTime.seconds(forHostTime: stamp.mHostTime) : Double(DispatchTime.now().uptimeNanoseconds)/1e9
            let list = UnsafeMutableAudioBufferListPointer(buffers)
            guard let first = list.first?.mData?.assumingMemoryBound(to: Float.self) else { return noErr }
            let dual = list.count >= 2
            let right = dual ? list[1].mData!.assumingMemoryBound(to: Float.self) : first.advanced(by: 1)
            let stride = dual ? 1 : 2
            var offset = 0
            while offset < Int(frameCount) {
                let count = min(blockLimit,Int(frameCount)-offset)
                renderer.render(left: first.advanced(by: offset*stride), right: right.advanced(by: offset*stride),
                    frames: count, stride: stride, at: at+Double(offset)/rate)
                offset += count
            }
            mailbox.rendered()
            return noErr
        }
        node = source
        engine.attach(source)
        engine.connect(source,to: engine.mainMixerNode,format: format)
    }

    func start(health: SystemHealth) {
        health.attachAudio(mailbox)
        owner.async {
            guard self.timer == nil else { return }
            self.recovery = AudioRecovery(health: health,clock: health.clock,
                open: { try self.openGraph() },close: { self.closeGraph() },
                playing: { self.engine.isRunning && !self.interrupted },
                progress: { self.mailbox.progressCount })
            let center = NotificationCenter.default
            self.observers = [
                center.addObserver(forName: AVAudioSession.interruptionNotification,object: nil,queue: nil) { [weak self] note in
                    let raw = note.userInfo?[AVAudioSessionInterruptionTypeKey] as? UInt
                    self?.owner.async {
                        guard let self = self else { return }
                        self.interrupted = raw == AVAudioSession.InterruptionType.began.rawValue
                        if self.interrupted { self.recovery?.failed() }
                    }
                },
                center.addObserver(forName: AVAudioSession.mediaServicesWereResetNotification,object: nil,queue: nil) { [weak self] _ in
                    self?.owner.async { self?.recovery?.failed() }
                },
                center.addObserver(forName: .AVAudioEngineConfigurationChange,object: nil,queue: nil) { [weak self] _ in
                    self?.owner.async {
                        guard let self = self, !self.engine.isRunning else { return }
                        self.recovery?.failed()
                    }
                }
            ]
            let timer = DispatchSource.makeTimerSource(queue: self.owner)
            self.timer = timer
            timer.schedule(deadline: .now(),repeating: Config.healthCheck)
            timer.setEventHandler { [weak self] in
                guard let self = self, !self.interrupted else { return }
                self.recovery?.step()
            }
            timer.resume()
        }
    }

    private func openGraph() throws {
        let session = AVAudioSession.sharedInstance()
        try session.setCategory(.playback,mode: .default,options: [.mixWithOthers,.allowBluetoothA2DP])
        try session.setPreferredIOBufferDuration(Config.pcmBlockDuration)
        try session.setActive(true)
        setup()
        guard node != nil else { throw NSError(domain: "HorusEyes.Audio",code: 1) }
        try engine.start()
    }
    private func closeGraph() {
        engine.stop()
        if let node = node { engine.detach(node); self.node = nil }
        engine = AVAudioEngine()
    }
    func stop() {
        owner.async {
            self.timer?.cancel()
            self.timer = nil
            self.observers.forEach { NotificationCenter.default.removeObserver($0) }
            self.observers = []
            self.recovery?.stop()
            self.recovery = nil
        }
    }

    func playEarcon(type: String) {
        let id: Int32 = ["PAUSE":1,"MUTE":2,"FLASH_ON":3,"FLASH_OFF":4][type] ?? 0
        mailbox.earcon(id)
        DispatchQueue.main.async { UIImpactFeedbackGenerator(style: .medium).impactOccurred() }
    }
}
