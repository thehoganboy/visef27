import XCTest
import AudioMailbox
@testable import HorusSafety

final class AudioDeliveryTests: XCTestCase {
    final class Clock { var now = 0.0 }
    final class Locked<T> {
        private let lock = NSLock()
        private var value: T
        init(_ value: T) { self.value = value }
        func get() -> T { lock.lock(); defer { lock.unlock() }; return value }
        func set(_ next: T) { lock.lock(); defer { lock.unlock() }; value = next }
    }
    // Models a failed one-shot C read while retaining the real publication/control stamp.
    final class ContendedSource: AudioSnapshotSource {
        let mailbox: AudioDecisionMailbox
        var dropReads = false
        init(_ mailbox: AudioDecisionMailbox) { self.mailbox = mailbox }
        var controlStamp: UInt64 { mailbox.controlStamp }
        func read(into snapshot: inout HEAudioSnapshot) -> Bool {
            dropReads ? false : mailbox.read(into: &snapshot)
        }
    }
    func hazard(_ critical: Bool = true) -> BudgetDecision {
        BudgetDecision(isActive: true,pan: critical ? 1 : -1,proximity: critical ? 0.8 : 0.05,
            distCM: critical ? 35 : 65,ttc: .infinity,volumeFactor: 1,cueMode: "SHARP_PING",
            threatLevel: critical ? "CRITICAL" : "WARNING",activeObstacleID: critical ? 7 : 8,
            evidenceState: "CURRENT")
    }
    @discardableResult func accept(_ health: SystemHealth, key: UInt64, at: Double,
                                  decision: BudgetDecision) -> Bool {
        guard health.cameraFrame(key,at), let ticket = health.begin(key,at) else { return false }
        return health.finish(ticket,decision)
    }
    func render(_ pcm: HazardPCMRenderer, at: Double? = nil) -> ([Float],[Float]) {
        var left = [Float](repeating: 0,count: 441)
        var right = left
        left.withUnsafeMutableBufferPointer { l in right.withUnsafeMutableBufferPointer { r in
            pcm.render(left: l.baseAddress!,right: r.baseAddress!,frames: 441,at: at)
        }}
        return (left,right)
    }
    func assertCenteredFault(_ output: ([Float],[Float]), file: StaticString = #filePath, line: UInt = #line) {
        XCTAssertEqual(output.0,output.1,file: file,line: line)
        XCTAssertGreaterThan(output.0.map(abs).max()!,0.01,file: file,line: line)
    }

    func testAcceptanceToPCMWithoutWatchdogBenchmark() {
        var samples: [Double] = []
        for _ in 0..<60 {
            let clock = Clock()
            let health = SystemHealth(audioEnabled: false,clock: { clock.now })
            let mailbox = AudioDecisionMailbox()
            health.attachAudio(mailbox)
            let pcm = HazardPCMRenderer(mailbox: mailbox,sampleRate: 44100,clock: { clock.now })
            XCTAssertTrue(accept(health,key: 1,at: 0,decision: hazard(false)))
            for _ in 0..<10 { _ = render(pcm) }
            XCTAssertEqual(render(pcm).0.map(abs).max()!,0)
            clock.now = 0.1
            XCTAssertTrue(health.cameraFrame(2,clock.now))
            let ticket = health.begin(2,clock.now)!
            let decision = hazard()
            let start = DispatchTime.now().uptimeNanoseconds
            let accepted = health.finish(ticket,decision)
            let output = render(pcm)
            let elapsed = Double(DispatchTime.now().uptimeNanoseconds-start)/1e6
            XCTAssertTrue(accepted)
            XCTAssertGreaterThan(output.1.map(abs).max()!,0.01)
            XCTAssertGreaterThan(output.1.map(abs).max()!,output.0.map(abs).max()!*3)
            samples.append(elapsed)
        }
        samples.sort()
        print(String(format: "[HE-002-R2 Swift HOST] 60 finish-acceptance-call-to-first-PCM-block trials (gate + publication + render), no watchdog; P50=%.3f ms P95=%.3f ms P99=%.3f ms",
            samples[29],samples[56],samples[59]))
    }

    func testAcceptanceToPacedPCMOnSeparateOwnerBenchmark() {
        var samples: [Double] = []
        for _ in 0..<60 {
            let health = SystemHealth(audioEnabled: false)
            let mailbox = AudioDecisionMailbox()
            health.attachAudio(mailbox)
            let pcm = HazardPCMRenderer(mailbox: mailbox,sampleRate: 44100)
            let ready = DispatchSemaphore(value: 0), accepted = DispatchSemaphore(value: 0)
            let done = DispatchSemaphore(value: 0)
            let start = Locked<UInt64>(0)
            let result = Locked<(Double,Float,Float)>((0,0,0))
            XCTAssertTrue(accept(health,key: 1,at: health.clock(),decision: hazard(false)))
            DispatchQueue.global().async {
                for _ in 0..<10 { _ = self.render(pcm) }
                ready.signal()
                guard accepted.wait(timeout: .now()+3) == .success else { done.signal(); return }
                // Mock the next native render wake-up at the accepted 10 ms block duration.
                Thread.sleep(forTimeInterval: Config.pcmBlockDuration)
                let output = self.render(pcm)
                let elapsed = Double(DispatchTime.now().uptimeNanoseconds-start.get())/1e6
                result.set((elapsed,output.0.map(abs).max()!,output.1.map(abs).max()!))
                done.signal()
            }
            XCTAssertEqual(ready.wait(timeout: .now()+3),.success)
            let at = health.clock()
            XCTAssertTrue(health.cameraFrame(2,at))
            let ticket = health.begin(2,at)!
            start.set(DispatchTime.now().uptimeNanoseconds)
            XCTAssertTrue(health.finish(ticket,hazard()))
            accepted.signal()
            XCTAssertEqual(done.wait(timeout: .now()+3),.success)
            let value = result.get()
            XCTAssertGreaterThan(value.2,0.01)
            XCTAssertGreaterThan(value.2,value.1*3)
            samples.append(value.0)
        }
        samples.sort()
        print(String(format: "[HE-002-R2 Swift HOST] 60 accepted-gate-to-PCM trials on separate render owner, 10 ms paced mock callback, 44.1 kHz/441 frames; P50=%.3f ms P95=%.3f ms P99=%.3f ms",
            samples[29],samples[56],samples[59]))
    }

    func testOriginalCoastDeadlineExpiresInsidePCMWithoutPublisher() {
        let clock = Clock()
        let health = SystemHealth(audioEnabled: false,clock: { clock.now })
        let mailbox = AudioDecisionMailbox()
        health.attachAudio(mailbox)
        let pcm = HazardPCMRenderer(mailbox: mailbox,sampleRate: 44100,clock: { clock.now })
        XCTAssertTrue(accept(health,key: 1,at: 0,decision: hazard()))
        _ = render(pcm)
        clock.now = 0.1
        health.cameraFailure()
        clock.now = 0.2
        XCTAssertTrue(accept(health,key: 2,at: clock.now,decision: BudgetDecision()))
        var snapshot = HEAudioSnapshot()
        mailbox.read(into: &snapshot)
        XCTAssertEqual(snapshot.expires_at,0.6,accuracy: 1e-9)
        XCTAssertEqual(snapshot.active,1)
        clock.now = 0.5
        let retained = render(pcm)
        XCTAssertGreaterThan(retained.1.map(abs).max()!,retained.0.map(abs).max()!*3)
        // No further health call/publication; a 10 ms block crosses 600 ms.
        let crossing = render(pcm,at: 0.595)
        XCTAssertTrue(zip(crossing.0.prefix(200),crossing.1.prefix(200)).contains { abs($0-$1) > 0.001 })
        XCTAssertEqual(Array(crossing.0.suffix(220)),Array(crossing.1.suffix(220)))
        clock.now = 0.7
        assertCenteredFault(render(pcm))
        print("[HE-002-R2 Swift] original 600 ms retention deadline enforced inside PCM block with watchdog/publication stalled PASS")
    }

    func testFailedReadCannotRestoreExpiredOrPausedCoordinates() {
        let clock = Clock()
        let health = SystemHealth(audioEnabled: false,clock: { clock.now })
        let box = AudioDecisionMailbox()
        health.attachAudio(box)
        let source = ContendedSource(box)
        let pcm = HazardPCMRenderer(mailbox: source,sampleRate: 44100,clock: { clock.now })
        XCTAssertTrue(accept(health,key: 1,at: 0,decision: hazard()))
        _ = render(pcm)
        source.dropReads = true
        clock.now = 0.61
        assertCenteredFault(render(pcm))
        clock.now = 1
        XCTAssertTrue(accept(health,key: 2,at: clock.now,decision: hazard()))
        source.dropReads = false
        _ = render(pcm)
        source.dropReads = true
        health.setPaused(true)
        var output = render(pcm)
        XCTAssertTrue(output.0.allSatisfy { $0 == 0 } && output.1.allSatisfy { $0 == 0 })
        health.refreshAudio()
        health.setPaused(false)
        assertCenteredFault(render(pcm))
        health.setMuted(true)
        output = render(pcm)
        XCTAssertTrue(output.0.allSatisfy { $0 == 0 } && output.1.allSatisfy { $0 == 0 })
        health.setMuted(false)
        assertCenteredFault(render(pcm))
        source.dropReads = false
        clock.now = 1.1
        XCTAssertTrue(accept(health,key: 3,at: clock.now,decision: hazard()))
        output = render(pcm)
        XCTAssertGreaterThan(output.1.map(abs).max()!,output.0.map(abs).max()!*3)
        print("[HE-002-R2 Swift] injected one-shot read misses: expiry, pause, mute, resume reject cached coordinates PASS")
    }

    func testDelayedWatchdogAndLateCompletionCannotOverwritePause() {
        let health = SystemHealth(audioEnabled: false)
        let box = AudioDecisionMailbox()
        health.attachAudio(box)
        let pcm = HazardPCMRenderer(mailbox: box,sampleRate: 44100)
        XCTAssertTrue(accept(health,key: 1,at: health.clock(),decision: hazard()))
        let at = health.clock()
        XCTAssertTrue(health.cameraFrame(2,at))
        let late = health.begin(2,at)!
        let ready = DispatchSemaphore(value: 0), proceed = DispatchSemaphore(value: 0)
        let done = DispatchSemaphore(value: 0)
        DispatchQueue.global().async {
            _ = health.snapshot()
            ready.signal()
            guard proceed.wait(timeout: .now()+3) == .success else { done.signal(); return }
            health.refreshAudio()
            done.signal()
        }
        XCTAssertEqual(ready.wait(timeout: .now()+3),.success)
        health.setPaused(true)
        proceed.signal()
        XCTAssertEqual(done.wait(timeout: .now()+3),.success)
        XCTAssertFalse(health.finish(late,hazard()))
        var output = render(pcm)
        XCTAssertTrue(output.0.allSatisfy { $0 == 0 } && output.1.allSatisfy { $0 == 0 })
        health.setPaused(false)
        output = render(pcm)
        assertCenteredFault(output)
    }

    func testWarningAndInvalidDeadlinesFailClosed() {
        let clock = Clock()
        let health = SystemHealth(audioEnabled: false,clock: { clock.now })
        let box = AudioDecisionMailbox()
        health.attachAudio(box)
        let pcm = HazardPCMRenderer(mailbox: box,sampleRate: 44100,clock: { clock.now })
        XCTAssertTrue(accept(health,key: 1,at: 0,decision: hazard(false)))
        clock.now = 0.5
        assertCenteredFault(render(pcm))
        for deadline in [Double.nan,-Double.infinity,0.49] {
            box.publish(hazard(),expiresAt: deadline)
            assertCenteredFault(render(pcm))
        }
    }

    func testCriticalReachesFirstCallbackBeforeAudioReadinessHeartbeat() {
        let clock = Clock()
        let health = SystemHealth(clock: { clock.now })
        let box = AudioDecisionMailbox()
        health.attachAudio(box)
        let pcm = HazardPCMRenderer(mailbox: box,sampleRate: 44100,clock: { clock.now })
        XCTAssertTrue(accept(health,key: 1,at: 0,decision: hazard()))
        XCTAssertEqual(health.snapshot().phase,.INITIALIZING)
        let output = render(pcm)
        XCTAssertGreaterThan(output.1.map(abs).max()!,output.0.map(abs).max()!*3)
        XCTAssertGreaterThan(output.1.map(abs).max()!,0.01)
        box.rendered()
        health.audioProgress()
        XCTAssertEqual(health.snapshot().phase,.OPERATIONAL)
    }

    func testConcurrentAcceptanceWatchPauseAndPCM() {
        let health = SystemHealth(audioEnabled: false)
        let box = AudioDecisionMailbox()
        health.attachAudio(box)
        let pcm = HazardPCMRenderer(mailbox: box,sampleRate: 44100)
        let group = DispatchGroup()
        group.enter()
        DispatchQueue.global().async {
            for key in 1...1000 {
                _ = self.accept(health,key: UInt64(key),at: health.clock(),decision: self.hazard())
            }
            group.leave()
        }
        group.enter()
        DispatchQueue.global().async {
            for _ in 0..<2000 { health.refreshAudio() }
            group.leave()
        }
        group.enter()
        DispatchQueue.global().async {
            for i in 0..<1000 {
                health.setPaused(i%2 == 0)
                health.setMuted(i%3 == 0)
            }
            group.leave()
        }
        for _ in 0..<2000 {
            let output = render(pcm)
            XCTAssertTrue(output.0.allSatisfy { $0.isFinite && abs($0) <= 1 })
            XCTAssertTrue(output.1.allSatisfy { $0.isFinite && abs($0) <= 1 })
        }
        XCTAssertEqual(group.wait(timeout: .now()+10),.success)
        health.setPaused(true)
        health.refreshAudio()
        let paused = render(pcm)
        XCTAssertTrue(paused.0.allSatisfy { $0 == 0 } && paused.1.allSatisfy { $0 == 0 })
        health.setPaused(false)
        health.setMuted(false)
        assertCenteredFault(render(pcm))
        XCTAssertTrue(accept(health,key: 1001,at: health.clock(),decision: hazard()))
        let recovered = render(pcm)
        XCTAssertGreaterThan(recovered.1.map(abs).max()!,recovered.0.map(abs).max()!*3)
        print("[HE-002-R2 Swift] concurrent acceptance/watchdog/pause/mute and 2000 render blocks recovered without stale coordinates PASS")
    }
}
