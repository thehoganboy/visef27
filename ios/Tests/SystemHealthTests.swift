import XCTest
@testable import HorusSafety

final class SystemHealthTests: XCTestCase {
    final class Clock { var now: Double = 0 }
    func critical() -> BudgetDecision {
        BudgetDecision(isActive: true,pan: 1,proximity: 0.8,distCM: 35,ttc: .infinity,
            volumeFactor: 1,cueMode: "SHARP_PING",threatLevel: "CRITICAL",
            activeObstacleID: 7,evidenceState: "CURRENT")
    }
    func cue(_ decision: BudgetDecision) -> String {
        if decision.isActive { return decision.evidenceState == "STALE" ? "STALE_CRITICAL" : decision.threatLevel }
        return decision.sensorFault ? "FAULT" : "SILENCE"
    }
    func testHE002SharedTraces() throws {
        let path = URL(fileURLWithPath: #filePath).deletingLastPathComponent()
            .deletingLastPathComponent().deletingLastPathComponent().appendingPathComponent("tests/he002_health_cases.json")
        let document = try JSONSerialization.jsonObject(with: Data(contentsOf: path)) as! [String:Any]
        let cases = document["cases"] as! [[String:Any]]
        var count = 0
        for testCase in cases {
            let clock = Clock()
            let health = SystemHealth(audioEnabled: testCase["audio"] as! Bool,clock: { clock.now })
            var pending: HealthTicket?
            for row in testCase["steps"] as! [[Any]] {
                let at = (row[0] as! NSNumber).doubleValue
                let event = row[1] as! String
                clock.now = at
                let label = String(describing: testCase["id"]!) + " at " + String(at)
                switch event {
                case "camera","work":
                    let key = (row[2] as! NSNumber).uint64Value
                    XCTAssertTrue(health.cameraFrame(key,at),label)
                    if event == "work" { pending = health.begin(key,at); XCTAssertNotNil(pending) }
                case "valid","invalid","fault_decision","warning_update":
                    let args = row[2] as! [Any]
                    let key = (args[0] as! NSNumber).uint64Value
                    XCTAssertTrue(health.cameraFrame(key,at),label)
                    let ticket = try XCTUnwrap(health.begin(key,at))
                    if event == "invalid" {
                        XCTAssertFalse(health.finish(ticket,error: args[1] as? String))
                    } else if event == "fault_decision" {
                        let mode = args[1] as! String
                        XCTAssertFalse(health.finish(ticket,BudgetDecision(
                            evidenceState: mode == "evidence" ? "FAULT" : "CURRENT",sensorFault: mode == "sensor")))
                    } else if event == "warning_update" {
                        var decision = critical()
                        decision.threatLevel = "WARNING"
                        decision.activeObstacleID = (args[1] as! NSNumber).intValue
                        XCTAssertTrue(health.finish(ticket,decision))
                    } else {
                        XCTAssertTrue(health.finish(ticket,(args[1] as! String) == "CRITICAL" ? critical() : BudgetDecision()))
                    }
                case "reject_frame":
                    let args = row[2] as! [Any]
                    let timestamp = (args[1] as? NSNumber)?.doubleValue ?? Double(args[1] as! String)!
                    XCTAssertFalse(health.cameraFrame((args[0] as! NSNumber).uint64Value,timestamp))
                case "obscured":
                    XCTAssertTrue(health.cameraFrame((row[2] as! NSNumber).uint64Value,at,visible: false))
                case "late": XCTAssertFalse(health.finish(try XCTUnwrap(pending),critical()))
                case "audio_fault": health.audioFailure()
                case "audio_pcm": health.audioProgress()
                case "pause": health.setPaused(row[2] as! Bool)
                case "mute": health.setMuted(row[2] as! Bool)
                default: break
                }
                XCTAssertEqual(health.snapshot().phase.rawValue,row[3] as! String,label)
                XCTAssertEqual(cue(health.output()),row[4] as! String,label)
                count += 1
            }
        }
        print("[HE-002-R1 Swift] " + String(cases.count) + " shared HE-002 traces, " + String(count) + " transitions PASS")
    }

    func testCriticalRetentionRecoveryThroughPCM() throws {
        let clock = Clock()
        let health = SystemHealth(audioEnabled: false,clock: { clock.now })
        let mailbox = AudioDecisionMailbox()
        let renderer = HazardPCMRenderer(mailbox: mailbox,sampleRate: 44100)
        var left = [Float](repeating: 0,count: 441)
        var right = left
        func render() {
            mailbox.publish(health.output())
            left.withUnsafeMutableBufferPointer { l in right.withUnsafeMutableBufferPointer { r in
                renderer.render(left: l.baseAddress!,right: r.baseAddress!,frames: 441)
            }}
        }
        health.cameraFrame(1,0)
        health.finish(try XCTUnwrap(health.begin(1,0)),critical())
        clock.now = 0.1
        health.cameraFailure()
        clock.now = 0.2
        health.cameraFrame(2,clock.now)
        health.finish(try XCTUnwrap(health.begin(2,clock.now)),BudgetDecision())
        XCTAssertEqual(health.snapshot().phase,.DEGRADED)
        XCTAssertEqual(cue(health.output()),"STALE_CRITICAL")
        render()
        XCTAssertGreaterThan(right.map(abs).max()!,left.map(abs).max()!*3)
        clock.now = 0.5
        XCTAssertEqual(cue(health.output()),"STALE_CRITICAL")
        clock.now = 0.6
        render()
        XCTAssertEqual(cue(health.output()),"FAULT")
        XCTAssertEqual(left,right)
        XCTAssertGreaterThan(left.map(abs).max()!,0.01)
        print("[HE-002-R1 Swift] UNKNOWN recovery retained critical PCM, expiry emitted fault PASS")
    }

    func testQualityAndUntrustedFallback() {
        var observation = ObstacleDetectionResult(x: 0,y: 0,bbox: (0,0,0,0),pan: 0,proximity: 0,
            distCM: 250,modeText: "OBJECT",uncertaintyScore: 0,isWall: false,
            sectorDists: ["LEFT":250,"CENTER":250,"RIGHT":250],allObstacles: [],
            isZeroLuxBlind: false,isOverheadHazard: false,isDropOffHazard: false,camWidth: 640,camHeight: 480)
        observation.sourceTrusted = false
        XCTAssertEqual(inferenceHealthError(observation),"VISUAL_EVIDENCE")
        observation.sourceTrusted = true
        for flag in ["DEGRADED","UNOBSERVABLE","UNKNOWN","FAULT","UNVERIFIED",""] {
            observation.qualityState = flag
            XCTAssertNotNil(inferenceHealthError(observation))
        }
        for sector in ["LEFT","CENTER","RIGHT"] {
            for invalidValue in [Float.nan,Float.infinity,-Float.infinity] {
                var sectors: [String:Float] = ["LEFT":250,"CENTER":250,"RIGHT":250]
                sectors[sector] = invalidValue
                let invalid = ObstacleDetectionResult(x: 0,y: 0,bbox: (0,0,0,0),pan: 0,proximity: 0,
                    distCM: 250,modeText: "OBJECT",uncertaintyScore: 0,isWall: false,
                    sectorDists: sectors,allObstacles: [],isZeroLuxBlind: false,
                    isOverheadHazard: false,isDropOffHazard: false,camWidth: 640,camHeight: 480)
                XCTAssertNotNil(inferenceHealthError(invalid))
            }
            let missing = ObstacleDetectionResult(x: 0,y: 0,bbox: (0,0,0,0),pan: 0,proximity: 0,
                distCM: 250,modeText: "OBJECT",uncertaintyScore: 0,isWall: false,
                sectorDists: ["LEFT":250,"CENTER":250,"RIGHT":250].filter { $0.key != sector },
                allObstacles: [],isZeroLuxBlind: false,isOverheadHazard: false,
                isDropOffHazard: false,camWidth: 640,camHeight: 480)
            XCTAssertNotNil(inferenceHealthError(missing))
        }
        XCTAssertEqual(lumaQuality([UInt8](repeating: 3,count: 64*48),width: 64,height: 48),"UNOBSERVABLE")
        var wall = [UInt8](repeating: 180,count: 64*48)
        for i in wall.indices {
            let column = i % 64
            let level = 174 + (12 * column) / 64
            wall[i] = UInt8(level)
        }
        XCTAssertEqual(lumaQuality(wall,width: 64,height: 48),"OBSERVABLE")
        XCTAssertNil(disparityHealthError([Float](repeating: 250,count: 64*48),width: 64,height: 48))
        XCTAssertNotNil(disparityHealthError([Float](repeating: .nan,count: 64*48),width: 64,height: 48))
    }

    func testAudioRecovery100CyclesAndNoDuplicateSession() {
        let clock = Clock()
        let health = SystemHealth(clock: { clock.now })
        var attempts = 0
        var live = 0
        var closed = 0
        var playing = true
        var count: UInt64 = 0
        let recovery = AudioRecovery(health: health,clock: { clock.now },open: {
            attempts += 1
            if attempts == 1 { throw NSError(domain: "injected",code: 1) }
            XCTAssertEqual(live,0)
            live += 1
        },close: {
            if live == 1 { live = 0; closed += 1 }
        },playing: { playing },progress: { count })
        recovery.step()
        XCTAssertTrue(health.snapshot().audioFailed)
        clock.now = 0.99
        recovery.step()
        XCTAssertEqual(attempts,1)
        for i in 0..<100 {
            clock.now = Double(i)*2+1
            playing = true
            recovery.step()
            XCTAssertEqual(live,1)
            count += 1
            recovery.step()
            XCTAssertFalse(health.snapshot().audioFailed)
            playing = false
            recovery.step()
            XCTAssertTrue(health.snapshot().audioFailed)
            XCTAssertEqual(live,0)
        }
        recovery.stop()
        XCTAssertEqual(closed,100)
        XCTAssertEqual(attempts,101)
        print("[HE-002-R1 Swift] 100 mock audio recovery cycles, peak one native session PASS")
    }

    func testHealthGateHostBenchmark() {
        let clock = Clock()
        let health = SystemHealth(audioEnabled: false,clock: { clock.now })
        let decision = critical()
        var samples: [Double] = []
        for i in 1...1000 {
            clock.now = Double(i)/30
            let start = DispatchTime.now().uptimeNanoseconds
            health.cameraFrame(UInt64(i),clock.now)
            let ticket = health.begin(UInt64(i),clock.now)!
            health.finish(ticket,decision)
            _ = health.output()
            samples.append(Double(DispatchTime.now().uptimeNanoseconds-start)/1000)
        }
        samples.sort()
        print(String(format: "[HE-002-R1 Swift HOST] health gate 1000 trials P50=%.3f us P95=%.3f us P99=%.3f us",
            samples[499],samples[949],samples[989]))
    }
}
