import XCTest
import AudioMailbox
@testable import HorusSafety

final class AuditorySafetyTests: XCTestCase {
    func obstacle(_ id: Int, _ distance: Float, pan: Float = 0, proximity: Float = 0.8,
                  uncertainty: Float = 0.1, mode: String = "OBJECT") -> SingleObstacle {
        SingleObstacle(id: id, x: 80+id*200, y: 100, bbox: (55+id*200,75,50,50),
            pan: pan, proximity: proximity, distCM: distance, modeText: mode,
            uncertaintyScore: uncertainty, isWall: false)
    }
    func scene(_ obstacles: [SingleObstacle], distance: Float = 250, fault: Bool = false) -> ObstacleDetectionResult {
        ObstacleDetectionResult(x: 0, y: 0, bbox: (0,0,1,1), pan: 0, proximity: 0, distCM: distance,
            modeText: fault ? "SENSOR_FAULT" : "OBJECT", uncertaintyScore: 0.1, isWall: false,
            sectorDists: ["LEFT":250,"CENTER":250,"RIGHT":250], allObstacles: obstacles,
            isZeroLuxBlind: fault, isOverheadHazard: false, isDropOffHazard: false,
            camWidth: 640, camHeight: 480)
    }
    func number(_ value: Any) -> Float {
        if value is NSNull { return .infinity }
        if let n = value as? NSNumber { return n.floatValue }
        return Float(value as! String)!
    }
    func assertNumber(_ actual: Float, _ expected: Float, file: StaticString = #filePath, line: UInt = #line) {
        if expected.isNaN { XCTAssertTrue(actual.isNaN,file: file,line: line) }
        else { XCTAssertEqual(actual,expected,file: file,line: line) }
    }

    func testSharedFixtures() throws {
        let path = URL(fileURLWithPath: #filePath).deletingLastPathComponent()
            .deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("tests/golden_test_cases.json")
        let document = try JSONSerialization.jsonObject(with: Data(contentsOf: path)) as! [String:Any]
        let cases = document["he001_cases"] as! [[String:Any]]
        var count = 0
        for testCase in cases {
            let budget = AuditoryBudgetManager()
            var snapshot = BudgetDecision()
            var previous: Double?
            for frame in testCase["frames"] as! [[String:Any]] {
                let at = (frame["at"] as? NSNumber)?.doubleValue ?? Double(frame["at"] as! String)!
                let rows = frame["candidates"] as! [[Any]]
                let observations = rows.map { row in
                    obstacle(Int(number(row[0])),number(row[1]),pan: number(row[3]),proximity: number(row[4]),
                        uncertainty: number(row[5]),mode: row.count > 6 ? row[6] as! String : "OBJECT")
                }
                var kin = KinematicsResult(threatLevel: frame["global_threat"] as? String ?? "WARNING",
                    frameTimestamp: at)
                for (index, obs) in observations.enumerated() {
                    let ttc = number(rows[index][2])
                    kin.obstacleTTCs[obs.id] = ttc
                    kin.obstacleVzs[obs.id] = ttc.isFinite ? 123 : 0
                }
                let result = budget.coordinate(obstacleResult: scene(observations,
                    distance: frame["scene_range"].map(number) ?? 250, fault: frame["fault"] as? Bool ?? false),
                    kinematicsResult: kin)
                let expected = frame["expect"] as! [Any]
                let id = Int(number(expected[0]))
                XCTAssertEqual(result.activeObstacleID,id,"\(testCase["id"]!) \(at)")
                XCTAssertEqual(result.threatLevel,expected[1] as! String)
                XCTAssertEqual(result.evidenceState,expected[2] as! String)
                XCTAssertEqual(result.isActive,id != 0)
                XCTAssertEqual(result.safeDirection,"NONE")
                XCTAssertEqual(result.volumeFactor,id == 0 ? 0 : 1)
                if result.evidenceState == "CURRENT" && previous != at {
                    let index = observations.firstIndex { $0.id == id }!
                    let obs = observations[index]
                    assertNumber(result.pan,obs.pan.isFinite ? obs.pan : 0)
                    assertNumber(result.proximity,obs.proximity.isFinite ? obs.proximity : 0)
                    assertNumber(result.distCM,obs.distCM)
                    assertNumber(result.ttc,number(rows[index][2]))
                    XCTAssertFalse(result.suppressedObstacles.contains { $0.id == id })
                    snapshot = result
                } else if result.evidenceState == "STALE" {
                    assertNumber(result.pan,snapshot.pan)
                    assertNumber(result.proximity,snapshot.proximity)
                    assertNumber(result.distCM,snapshot.distCM)
                    assertNumber(result.ttc,snapshot.ttc)
                    XCTAssertEqual(result.cueMode,snapshot.cueMode)
                    XCTAssertGreaterThan(result.evidenceAgeSeconds,0)
                } else if id == 0 {
                    XCTAssertEqual(result.guidanceState,"PATH_UNVERIFIED")
                    XCTAssertEqual(result.sensorFault,result.evidenceState == "FAULT")
                    XCTAssertTrue(result.ttc.isNaN)
                }
                previous = at
                count += 1
            }
        }
        print("[HE-001 iOS] Shared fixtures \(cases.count) sequences, \(count) frames PASS")
    }

    func test512RandomizedOrderBoundaryAndTies() {
        var seed: UInt64 = 1001
        func next(_ bound: Int) -> Int {
            seed = seed &* 6364136223846793005 &+ 1
            return Int((seed >> 32) % UInt64(bound))
        }
        for _ in 0..<512 {
            let distance: Float = [39.999,40,40.001,260][next(4)]
            let ttc: Float = [0.8,1,1.001,.infinity][next(4)]
            let warning = obstacle(2,41,pan: -0.6,proximity: 0.98)
            let other = obstacle(3,distance,pan: 0.6,proximity: 0,uncertainty: Float(next(1000))/1000)
            let budget = AuditoryBudgetManager()
            _ = budget.coordinate(obstacleResult: scene([warning]),
                kinematicsResult: KinematicsResult(obstacleTTCs: [2:1.01],frameTimestamp: 0))
            let observations = next(2) == 0 ? [warning,other] : [other,warning]
            let decision = budget.coordinate(obstacleResult: scene(observations),
                kinematicsResult: KinematicsResult(obstacleTTCs: [2:1.01,3:ttc],frameTimestamp: 0.1))
            let critical = distance <= 40 || ttc <= 1
            XCTAssertEqual(decision.activeObstacleID,critical ? 3 : 2)
            XCTAssertEqual(decision.threatLevel,critical ? "CRITICAL" : "WARNING")
            let a = obstacle(3,40,uncertainty: 0.99)
            let b = obstacle(8,40,uncertainty: 0.01)
            let tied = budget.coordinate(obstacleResult: scene(next(2) == 0 ? [a,b] : [b,a]),
                kinematicsResult: KinematicsResult(obstacleTTCs: [3:.infinity,8:.infinity],frameTimestamp: 0.2))
            XCTAssertEqual(tied.activeObstacleID,3)
        }
        print("[HE-001 iOS] 512 seeded ordering, boundary, uncertainty, tie trials PASS")
    }

    func testTrackingAndDetectionToPCM() {
        let engine = KinematicsEngine()
        let budget = AuditoryBudgetManager()
        let mailbox = AudioDecisionMailbox()
        let renderer = HazardPCMRenderer(mailbox: mailbox,sampleRate: 44100)
        var left = [Float](repeating: 0,count: 441)
        var right = left
        func pcm() -> (Float,Float) {
            left.withUnsafeMutableBufferPointer { l in
                right.withUnsafeMutableBufferPointer { r in
                    renderer.render(left: l.baseAddress!,right: r.baseAddress!,frames: 441)
                }
            }
            XCTAssertTrue(left.allSatisfy { $0.isFinite && abs($0) <= 1 })
            XCTAssertTrue(right.allSatisfy { $0.isFinite && abs($0) <= 1 })
            return (left.map(abs).max()!,right.map(abs).max()!)
        }
        func process(_ observations: [SingleObstacle], _ at: Double, _ frame: UInt64) -> BudgetDecision {
            var result = scene(observations)
            let kin = engine.compute(obstacleResult: result,frameId: frame,timestamp: at,aeSettleRemaining: 0,measurementTimestamp:at)
            result.allObstacles = kin.trackedObstacles
            let decision = budget.coordinate(obstacleResult: result,kinematicsResult: kin)
            mailbox.publish(decision)
            return decision
        }
        let warning = obstacle(1,65,pan: -1,proximity: 0.05)
        _ = process([warning],0,1)
        XCTAssertGreaterThan(pcm().0,0.01)
        for _ in 0..<9 { _ = pcm() }
        XCTAssertLessThan(pcm().0,0.0001)
        let critical = obstacle(2,35,pan: 1,proximity: 0)
        let selected = process([warning,critical],0.1,2)
        XCTAssertEqual(selected.pan,1)
        XCTAssertEqual(selected.proximity,0)
        XCTAssertEqual(selected.ttc,.infinity)
        XCTAssertEqual(selected.threatLevel,"CRITICAL")
        var output = pcm()
        XCTAssertGreaterThan(output.1,output.0*4)
        XCTAssertGreaterThan(output.1,0.01)
        XCTAssertEqual(process([],0.7,2).activeObstacleID,selected.activeObstacleID)
        let rejected=process([],0.1,3)
        XCTAssertEqual(rejected.evidenceState,"FAULT")
        XCTAssertTrue(rejected.sensorFault)
        XCTAssertEqual(rejected.activeObstacleID,selected.activeObstacleID)
        for (frame,at) in [(UInt64(3),0.3),(UInt64(4),0.6)] {
            let retained = process([],at,frame)
            XCTAssertEqual(retained.evidenceState,"STALE")
            XCTAssertEqual(retained.pan,selected.pan)
            XCTAssertEqual(retained.distCM,35)
            XCTAssertEqual(retained.ttc,.infinity)
            var peak: Float = 0
            for _ in 0..<35 { peak = max(peak,pcm().1) }
            XCTAssertGreaterThan(peak,0.01)
        }
        XCTAssertEqual(process([],0.71,5).threatLevel,"UNKNOWN")
        XCTAssertEqual(pcm().0,0)
        _ = process([critical],1,6)
        _ = process([],1.2,7)
        let replacement = process([obstacle(0,39,pan: -1)],1.3,8)
        XCTAssertEqual(replacement.evidenceState,"CURRENT")
        XCTAssertNotEqual(replacement.activeObstacleID,selected.activeObstacleID)
        output = pcm()
        XCTAssertGreaterThan(output.0,output.1*4)
        let fault = BudgetDecision(evidenceState: "FAULT",sensorFault: true)
        mailbox.publish(fault)
        output = pcm()
        XCTAssertGreaterThan(output.0,0.01)
        XCTAssertEqual(output.0,output.1)
        print("[HE-001 iOS] Production detection → tracking → coordinator → PCM preemption/coast/expiry/fault PASS")
    }

    func testTrackIDsSurviveReorderingAndTTCAreIndependent() {
        let engine = KinematicsEngine()
        var firstID = 0
        var secondID = 0
        var final = KinematicsResult()
        for i in 0..<8 {
            let approaching = obstacle(1,Float(150-i*6),pan: -0.5)
            let stationary = obstacle(2,35,pan: 0.5)
            final = engine.compute(obstacleResult: scene(i%2 == 0 ? [approaching,stationary] : [stationary,approaching]),
                frameId: UInt64(i+1),timestamp: 100+Double(i)*0.05,aeSettleRemaining: 0,measurementTimestamp:100+Double(i)*0.05)
            let a = final.trackedObstacles.first { $0.pan < 0 }!.id
            let b = final.trackedObstacles.first { $0.pan > 0 }!.id
            if i == 0 { firstID = a; secondID = b }
            XCTAssertEqual(a,firstID)
            XCTAssertEqual(b,secondID)
        }
        XCTAssertTrue(final.obstacleTTCs[firstID]!.isFinite)
        XCTAssertEqual(final.obstacleTTCs[secondID],.infinity)
        XCTAssertEqual(final.obstacleVzs[secondID],0)
        let duplicate = engine.compute(obstacleResult: scene([]),frameId: 9,timestamp: 100.35,aeSettleRemaining: 0)
        XCTAssertEqual(duplicate.obstacleTTCs,final.obstacleTTCs)
        print("[HE-001 iOS] Stable tracks, independent TTC, repeated timestamps PASS")
    }

    func testConcurrentMailboxCoherence() {
        let mailbox = AudioDecisionMailbox()
        let finished = expectation(description: "producer finished")
        DispatchQueue.global().async {
            for i in 1...20000 {
                mailbox.publish(BudgetDecision(isActive: true,pan: i%2 == 0 ? 1 : -1,
                    proximity: i%2 == 0 ? 1 : 0,ttc: Float(i),activeObstacleID: i))
                if i%17 == 0 { mailbox.earcon(1) }
            }
            finished.fulfill()
        }
        var snapshot = HEAudioSnapshot()
        for _ in 0..<20000 {
            mailbox.read(into: &snapshot)
            if snapshot.obstacle_id > 0 {
                XCTAssertEqual(snapshot.ttc,Float(snapshot.obstacle_id))
                XCTAssertEqual(snapshot.pan,snapshot.obstacle_id%2 == 0 ? 1 : -1)
                XCTAssertEqual(snapshot.proximity,snapshot.obstacle_id%2 == 0 ? 1 : 0)
            }
        }
        wait(for: [finished],timeout: 5)
        print("[HE-001 iOS] 20,000 concurrent publications/read attempts yielded coherent snapshots PASS")
    }

    func testDecisionToPCMHostBenchmark() {
        let mailbox = AudioDecisionMailbox()
        let renderer = HazardPCMRenderer(mailbox: mailbox,sampleRate: 44100)
        var left = [Float](repeating: 0,count: 441)
        var right = left
        let warning = BudgetDecision(isActive: true,pan: -1,proximity: 0.05,ttc: .infinity,
            volumeFactor: 1,cueMode: "SHARP_PING",threatLevel: "WARNING",activeObstacleID: 1)
        let critical = BudgetDecision(isActive: true,pan: 1,proximity: 0,ttc: 0.8,
            volumeFactor: 1,cueMode: "SHARP_PING",threatLevel: "CRITICAL",activeObstacleID: 2)
        func render() {
            left.withUnsafeMutableBufferPointer { l in
                right.withUnsafeMutableBufferPointer { r in
                    renderer.render(left: l.baseAddress!,right: r.baseAddress!,frames: 441)
                }
            }
        }
        var samples: [Double] = []
        for _ in 0..<60 {
            mailbox.publish(warning)
            for _ in 0..<10 { render() }
            let start = DispatchTime.now().uptimeNanoseconds
            mailbox.publish(critical)
            render()
            XCTAssertGreaterThan(right.map(abs).max()!,0.01)
            samples.append(Double(DispatchTime.now().uptimeNanoseconds-start)/1e6)
        }
        samples.sort()
        print(String(format: "[HE-001 iOS HOST] 60 synchronous publication-to-first-PCM-block trials, 44.1 kHz, 441 frames P50=%.3f ms P95=%.3f ms P99=%.3f ms",
            samples[29],samples[56],samples[59]))
    }

    func testHE008R1TimestampIntegrity() throws {
        let path=URL(fileURLWithPath:#filePath).deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent().appendingPathComponent("tests/he008_scheduling_cases.json")
        let doc=try JSONSerialization.jsonObject(with:Data(contentsOf:path)) as! [String:Any]
        for c in doc["timestamp_integrity"] as! [[String:Any]] { for timed in [false,true] {
            let budget=AuditoryBudgetManager(timeBased:timed)
            for f in c["frames"] as! [[String:Any]] {
                let kind=f["kind"] as! String
                let at=(f["at"] as? NSNumber)?.doubleValue ?? (f["at"] as? String).flatMap(Double.init)
                let a=obstacle(1,kind=="critical" ? 35:kind=="challenger" ? 45:75,proximity:0.8),b=obstacle(2,65,proximity:0.8)
                var kin=KinematicsResult(frameTimestamp:at)
                kin.obstacleTTCs=[1:kind=="challenger" ? 1.01:Float.infinity,2:Float.infinity]
                let d=budget.coordinate(obstacleResult:scene(kind=="missing" ? []:[a,b]),kinematicsResult:kin)
                let proof=(d.hazardEvidence["frame_timestamp_s"] as? NSNumber)?.doubleValue
                print("[HE008_R1_TIMESTAMP] \(c["id"]!) timed=\(timed) input=\(f) id=\(d.activeObstacleID) evidence=\(d.evidenceState) proof=\(String(describing:proof))")
                XCTAssertEqual(d.activeObstacleID,f[timed ? "expected_time":"expected_legacy"] as! Int)
                XCTAssertEqual(d.evidenceState,f["evidence"] as! String)
                XCTAssertEqual(d.sensorFault,f["rejected"] as! Bool)
                if d.sensorFault {XCTAssertFalse(WarningCadence.eligible(d))}
                XCTAssertEqual(proof,(f["proof_at"] as? NSNumber)?.doubleValue)
            }
        }}
    }

    func testHE008R1ProductionSelectionMatchesA0() {
        let old=LegacyHE008Budget(),modern=AuditoryBudgetManager()
        XCTAssertFalse(Config.audioTimeHysteresisResearch);XCTAssertFalse(Config.audioAdaptiveResearch)
        for i in 0..<512 {
            let a=obstacle(1,i%31==0 ? 35:i%7<3 ? 45:75,pan:-0.5,proximity:0.8),b=obstacle(2,65,pan:0.5,proximity:0.8)
            var kin=KinematicsResult(frameTimestamp:10+Double(i)/30)
            kin.obstacleTTCs=[1:Float.infinity,2:Float.infinity]
            let x=old.coordinate(obstacleResult:scene([a,b]),kinematicsResult:kin)
            let y=modern.coordinate(obstacleResult:scene([a,b]),kinematicsResult:kin)
            XCTAssertEqual(x.activeObstacleID,y.activeObstacleID);XCTAssertEqual(x.threatLevel,y.threatLevel)
            XCTAssertEqual(x.evidenceState,y.evidenceState);XCTAssertEqual(x.pan,y.pan)
            XCTAssertEqual(x.proximity,y.proximity);XCTAssertEqual(x.distCM,y.distCM)
            XCTAssertEqual(x.cueMode,y.cueMode)
        }
    }

    func testHE008SharedSchedulingAndOccupancy() throws {
        let path=URL(fileURLWithPath:#filePath).deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent().appendingPathComponent("tests/he008_scheduling_cases.json")
        let doc=try JSONSerialization.jsonObject(with:Data(contentsOf:path)) as! [String:Any]
        for c in doc["hysteresis"] as! [[String:Any]] {
            let budget=AuditoryBudgetManager(timeBased:true)
            for f in c["frames"] as! [[String:Any]] {
                let challenger=f["challenger"] as! Bool
                let a=obstacle(1,challenger ? 45:75,proximity:0.8),b=obstacle(2,65,proximity:0.8)
                var kin=KinematicsResult(frameTimestamp:(f["at"] as? NSNumber)?.doubleValue ?? Double(f["at"] as! String)!)
                kin.obstacleTTCs=[1:challenger ? 1.01:Float.infinity,2:Float.infinity]
                let d=budget.coordinate(obstacleResult:scene([a,b]),kinematicsResult:kin)
                XCTAssertEqual(d.activeObstacleID,f["expected"] as! Int,c["id"] as! String)
                XCTAssertEqual(d.threatLevel,"WARNING")
            }
        }
        for c in doc["freshness"] as! [[String:Any]] {
            func value(_ v: Any) -> Double? { if v is NSNull {return nil};return (v as? NSNumber)?.doubleValue ?? Double(v as! String) }
            XCTAssertEqual(WarningCadence.fresh(value(c["at"]!),value(c["now"]!)!),c["expected"] as! Bool)
        }
        for c in doc["cadence"] as! [[String:Any]] {
            let p=WarningCadence(rate:1000,enabled:c["enabled"] as! Bool)
            for f in c["steps"] as! [[String:Any]] {
                for _ in 0..<(f["frames"] as! Int) { p.observe(1,1,UInt8(f["category"] as! Int),1,1) }
                let z=(f["z"] as? NSNumber)?.floatValue ?? Float.nan
                let t=(f["ttc"] as? NSNumber)?.floatValue ?? Float.infinity
                let interval=p.interval(f["base"] as! Double,Int64(f["id"] as! Int),f["eligible"] as! Bool,f["critical"] as! Bool,f["fault"] as! Bool,z,t)
                XCTAssertEqual(interval,f["expected"] as! Double,accuracy:1e-9)
            }
        }
    }

    func testHE008ProductionPcmAdaptiveAndCriticalOverride() {
        let ma=AudioDecisionMailbox(),mb=AudioDecisionMailbox()
        let a=HazardPCMRenderer(mailbox:ma,sampleRate:44100,researchAdaptive:false)
        let b=HazardPCMRenderer(mailbox:mb,sampleRate:44100,researchAdaptive:true)
        var d=BudgetDecision();d.isActive=true;d.activeObstacleID=1;d.threatLevel="WARNING";d.distCM=100;d.proximity=0.6;d.ttc = .infinity
        d.volumeFactor=1;d.cueMode="SHARP_PING";d.evidenceState="CURRENT"
        d.hazardEvidence=["frame_timestamp_s":0.0,"frame_timestamp_basis":"HEALTH_MONOTONIC","hazard_type":"OBSTACLE","calibration_trust":"VERIFIED","evidence_status":"CURRENT","motion_status":"NONCLOSING","motion_uncertainty":"VERIFIED_BOUNDED","uncertainty_provenance":"STIPULATED_SYNTHETIC_REFERENCE_ONLY","numerical_validity":"VALID","visual_observability":"OBSERVABLE"]
        ma.publish(d);mb.publish(d)
        let left=UnsafeMutablePointer<Float>.allocate(capacity:441),right=UnsafeMutablePointer<Float>.allocate(capacity:441)
        defer { left.deallocate();right.deallocate() }
        for i in 0..<700 { let now=Double(i)/100;d.hazardEvidence["frame_timestamp_s"]=now;ma.publish(d);mb.publish(d);a.render(left:left,right:right,frames:441,at:now);b.render(left:left,right:right,frames:441,at:now) }
        XCTAssertLessThan(b.cadence.counts[0],a.cadence.counts[0])
        let scene=DepthPostprocessor(gridW:64,gridH:48).evaluate(rawDisparity:Array(repeating:1200,count:64*48),w:640,h:480,meanLuma:100)
        let motion=KinematicsEngine().compute(obstacleResult:scene,frameId:1,timestamp:7,aeSettleRemaining:0)
        let selected=AuditoryBudgetManager().coordinate(obstacleResult:scene,kinematicsResult:motion)
        let health=SystemHealth(audioEnabled:false,clock:{7})
        XCTAssertTrue(health.cameraFrame(1,7));XCTAssertTrue(health.finish(health.begin(1,7)!,selected))
        mb.publish(health.output())
        b.render(left:left,right:right,frames:441,at:7)
        XCTAssertGreaterThan((0..<441).map {abs(left[$0])}.max()!,0.01)
        XCTAssertEqual(b.cadence.safetyOverride,"CRITICAL")
        XCTAssertEqual(b.cadence.baselineInterval,b.cadence.scheduledInterval)
    }

    func testHE008DisabledCadenceMatchesA0Pcm() {
        let mailbox=AudioDecisionMailbox()
        // Each owner has its own phase registers but consumes identical coherent publications.
        let modern=HazardPCMRenderer(mailbox:mailbox,sampleRate:44100)
        let oldMailbox=LegacyHE008Mailbox(),baseline=LegacyHE008Pcm(mailbox:oldMailbox,sampleRate:44100)
        let a=UnsafeMutablePointer<Float>.allocate(capacity:882),b=UnsafeMutablePointer<Float>.allocate(capacity:882)
        defer {a.deallocate();b.deallocate()}
        for i in 0..<80 {
            var d=BudgetDecision();d.isActive=true;d.activeObstacleID=1;d.distCM=100;d.proximity=0.1+Float(i%7)/10
            d.pan=i%2==0 ? -0.5:0.5;d.volumeFactor=1;d.threatLevel=(30..<50).contains(i) ? "CRITICAL":"WARNING"
            d.cueMode=i%3==0 ? "SHARP_PING":"ACOUSTIC_BLUR";d.sensorFault=i>=60
            mailbox.publish(d);oldMailbox.publish(d)
            if i==15 {mailbox.earcon(3);oldMailbox.earcon(3)}
            baseline.render(left:a,right:a.advanced(by:441),frames:441,at:Double(i)/100)
            modern.render(left:b,right:b.advanced(by:441),frames:441,at:Double(i)/100)
            for sample in 0..<882 {XCTAssertEqual(a[sample],b[sample],accuracy:1e-6)}
        }
    }
}
