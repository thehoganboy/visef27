import Foundation
import AVFoundation
import UIKit

final class SpatialAudioEngine: ObservableObject {
    private let engine = AVAudioEngine()
    private let mailbox = AudioDecisionMailbox()
    private var node: AVAudioSourceNode?

    private func setup() {
        guard node == nil else { return }
        let rate = engine.outputNode.outputFormat(forBus: 0).sampleRate
        guard rate > 8000, let format = AVAudioFormat(standardFormatWithSampleRate: rate, channels: 2) else { return }
        let renderer = HazardPCMRenderer(mailbox: mailbox, sampleRate: Float(rate))
        let blockLimit = max(1,Int(rate*Config.pcmBlockDuration))
        let source = AVAudioSourceNode { _, _, frameCount, buffers -> OSStatus in
            let list = UnsafeMutableAudioBufferListPointer(buffers)
            guard let first = list.first?.mData?.assumingMemoryBound(to: Float.self) else { return noErr }
            let dual = list.count >= 2
            let right = dual ? list[1].mData!.assumingMemoryBound(to: Float.self) : first.advanced(by: 1)
            let stride = dual ? 1 : 2
            var offset = 0
            while offset < Int(frameCount) {
                let count = min(blockLimit,Int(frameCount)-offset)
                renderer.render(left: first.advanced(by: offset*stride), right: right.advanced(by: offset*stride),
                    frames: count, stride: stride)
                offset += count
            }
            return noErr
        }
        node = source
        engine.attach(source)
        engine.connect(source,to: engine.mainMixerNode,format: format)
    }

    func start() {
        guard !engine.isRunning else { return }
        do {
            let session = AVAudioSession.sharedInstance()
            try session.setCategory(.playback,mode: .default,options: [.mixWithOthers])
            try session.setPreferredIOBufferDuration(Config.pcmBlockDuration)
            try session.setActive(true)
            setup()
            try engine.start()
        } catch { print("[Audio] \(error)") }
    }

    func stop() {
        mailbox.publish(BudgetDecision())
        engine.stop()
    }

    func update(decision: BudgetDecision) { mailbox.publish(decision) }

    func playEarcon(type: String) {
        let id: Int32 = ["PAUSE":1,"MUTE":2,"FLASH_ON":3,"FLASH_OFF":4][type] ?? 0
        mailbox.earcon(id)
        DispatchQueue.main.async { UIImpactFeedbackGenerator(style: .medium).impactOccurred() }
    }
}
