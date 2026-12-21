import XCTest
import Foundation
import AudioMailbox
@testable import HorusSafety

final class HE008ReplayTests: XCTestCase {
    private func quantiles(_ values: [Double]) -> [String:Any] {
        let s=values.sorted()
        func p(_ q: Double) -> Any {
            guard !s.isEmpty else { return NSNull() }
            let at=q*Double(s.count-1),i=Int(q*Double(s.count-1))
            return s[i]+(s[min(i+1,s.count-1)]-s[i])*(at-Double(i))
        }
        return ["count":s.count,"p50":p(0.5),"p95":p(0.95),"p99":p(0.99),"max":s.last.map {$0 as Any} ?? NSNull()]
    }
    private func number(_ value: Any?) -> Float { (value as? NSNumber)?.floatValue ?? ((value as? String)=="INF" ? .infinity:.nan) }

    func testNativeReplayAblations() throws {
        guard ProcessInfo.processInfo.environment["HE008_RUN_REPLAY"]=="1" else {
            print("[HE008_REPLAY] NOT_RUN: set HE008_RUN_REPLAY=1 for the offline native benchmark");return
        }
        let path=URL(fileURLWithPath:#filePath).deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent().appendingPathComponent("tests/he008_replay_traces.json")
        let document=try JSONSerialization.jsonObject(with:Data(contentsOf:path)) as! [String:Any]
        var violations=[String]()
        for c in document["cases"] as! [[String:Any]] { for variant in ["A0","A1","A2","A3"] {
            let timeBased=variant=="A1" || variant=="A3",adaptive=variant=="A2" || variant=="A3"
            let frames=c["frames"] as! [[String:Any]]
            var now=0.0,index=0,key: UInt64=0,generation: UInt64?
            let health=SystemHealth(audioEnabled:false,clock:{now})
            var modernBudget=AuditoryBudgetManager(timeBased:timeBased),oldBudget=LegacyHE008Budget()
            let mailbox=AudioDecisionMailbox(),oldMailbox=LegacyHE008Mailbox()
            var modern=HazardPCMRenderer(mailbox:mailbox,sampleRate:44100,researchAdaptive:adaptive)
            var legacy=LegacyHE008Pcm(mailbox:oldMailbox,sampleRate:44100)
            let left=UnsafeMutablePointer<Float>.allocate(capacity:441),right=UnsafeMutablePointer<Float>.allocate(capacity:441)
            defer {left.deallocate();right.deallocate()}
            var restarted=Set<Double>(),earcons=Set<Int>()
            var category=0,previousTarget=0,switches=0,priorCritical=0,episodes=0,missed=0
            var firstDesired: Int?,firstPcm: Int?,awaiting: Int?
            var scheduleRows=[[String:Any]](),lastPcmOnset: Double?
            var response=[Double](),renderTimes=[Double](),decisionTimes=[Double]()
            var occupied=[Int64](repeating:0,count:4),alerts=[Int](repeating:0,count:3),lastSignal=[Int](repeating:-1000000000,count:3)
            let thresholds: [Float]=[1e-5,1e-4,1e-3]
            var sensitivity=[Int64](repeating:0,count:3)
            var observedFrames=0
            var silent=0,maxSilent=0,clipped=0,invalid=0
            let blocks=Int((c["duration_s"] as! Double)*100)
            func within(_ name: String) -> Bool {
                (c[name] as? [[Double]] ?? []).contains {now >= $0[0] && now < $0[1]}
            }
            for block in 0..<blocks {
                now=Double(block)/100
                health.setPaused(within("pause"));health.setMuted(within("mute"))
                for at in c["restart"] as? [Double] ?? [] where now>=at && !restarted.contains(at) {
                    restarted.insert(at);health.setPaused(true);health.setPaused(false);generation=nil
                    modern=HazardPCMRenderer(mailbox:mailbox,sampleRate:44100,researchAdaptive:adaptive)
                    legacy=LegacyHE008Pcm(mailbox:oldMailbox,sampleRate:44100)
                }
                while (index < frames.count) && ((frames[index]["at"] as! Double) <= now + 1e-9) {
                    let f=frames[index];index += 1;key += 1
                    let at=f["at"] as! Double
                    guard health.cameraFrame(key,at,visible:f["visible"] as! Bool),let ticket=health.begin(key,at) else {continue}
                    if generation != ticket.generation {modernBudget=AuditoryBudgetManager(timeBased:timeBased);oldBudget=LegacyHE008Budget();generation=ticket.generation}
                    var observations=[SingleObstacle](),kin=KinematicsResult(frameTimestamp:at)
                    for q in f["candidates"] as! [[String:Any]] {
                        let id=q["id"] as! Int,z=number(q["distance_cm"]),t=number(q["ttc_s"])
                        let o=SingleObstacle(id:id,x:80+id*100,y:100,bbox:(50,75,50,50),pan:number(q["pan"]),proximity:number(q["proximity"]),distCM:z,
                            modeText:q["mode"] as! String,uncertaintyScore:(q["uncertainty"] as? NSNumber)?.floatValue ?? 0.1,isWall:false)
                        observations.append(o);kin.obstacleTTCs[id]=t
                        kin.obstacleThreats[id]=HazardPolicy.classify(z,t,HazardPolicy.type(o.modeText),q["motion"] as! String)
                        var e=HazardPolicy.evidence(o,at,t,0,q["motion"] as! String)
                        if q["verified"] as! Bool {e["calibration_trust"]="VERIFIED";e["evidence_status"]="CURRENT";e["motion_uncertainty"]="VERIFIED_BOUNDED";e["uncertainty_provenance"]="STIPULATED_SYNTHETIC_REFERENCE_ONLY"}
                        kin.hazardEvidence[id]=e
                    }
                    let scene=ObstacleDetectionResult(x:0,y:0,bbox:(0,0,1,1),pan:0,proximity:0.6,distCM:observations.first?.distCM ?? 250,
                        modeText:"OBJECT",uncertaintyScore:0.1,isWall:false,sectorDists:["LEFT":250,"CENTER":250,"RIGHT":250],allObstacles:observations,
                        isZeroLuxBlind:false,isOverheadHazard:false,isDropOffHazard:false,camWidth:640,camHeight:480)
                    let start=DispatchTime.now().uptimeNanoseconds
                    let d=variant=="A0" ? oldBudget.coordinate(obstacleResult:scene,kinematicsResult:kin):modernBudget.coordinate(obstacleResult:scene,kinematicsResult:kin)
                    decisionTimes.append(Double(DispatchTime.now().uptimeNanoseconds-start)/1e6)
                    health.finish(ticket,d)
                }
                let d=health.output();mailbox.publish(d);oldMailbox.publish(d)
                for (i,event) in (c["earcons"] as? [[String:Any]] ?? []).enumerated() where now>=event["at"] as! Double && !earcons.contains(i) {
                    earcons.insert(i);oldMailbox.earcon(event["kind"] as! String=="FLASH_ON" ? 3:4);mailbox.earcon(event["kind"] as! String=="FLASH_ON" ? 3:4)
                }
                category=d.isActive && d.threatLevel=="CRITICAL" ? 2:d.sensorFault ? 4:d.isActive ? 1:0
                let id=d.isActive ? d.activeObstacleID:0
                if id != 0 && previousTarget != 0 && id != previousTarget {switches += 1}
                if id != 0 {previousTarget=id}
                if (category==1 || category==2) && firstDesired==nil {firstDesired=block*441}
                let criticalID=category==2 ? id:0
                if criticalID != 0 && criticalID != priorCritical {if awaiting != nil {missed += 1};awaiting=block*441;episodes += 1}
                priorCritical=criticalID
                if within("stalled_output") {continue}
                let start=DispatchTime.now().uptimeNanoseconds
                let chunks=c["id"] as! String=="backpressure" ? [37,41,100,263]:[441]
                var offset=0
                for count in chunks {
                    if variant=="A0" {legacy.render(left:left.advanced(by:offset),right:right.advanced(by:offset),frames:count,at:now+Double(offset)/44100)}
                    else {modern.render(left:left.advanced(by:offset),right:right.advanced(by:offset),frames:count,at:now+Double(offset)/44100)}
                    offset += count
                }
                renderTimes.append(Double(DispatchTime.now().uptimeNanoseconds-start)/1e6)
                let measure=variant=="A0" ? legacy.measurement:modern.cadence
                for i in 0..<441 {
                    let cursor=block*441+i,magnitude=max(abs(left[i]),abs(right[i]))
                    if !left[i].isFinite {invalid += 1};if !right[i].isFinite {invalid += 1}
                    if abs(left[i])>=0.999 {clipped += 1};if abs(right[i])>=0.999 {clipped += 1}
                    for j in 0..<3 where magnitude>thresholds[j] {sensitivity[j] += 1}
                    let flags=measure.recentFlag(441-i)
                    if magnitude>1e-4 {occupied[3] += 1}
                    let bit: UInt8=category==1 ? 1:category==2 ? 2:category==4 ? 4:0
                    let present=bit != 0 && flags & bit != 0
                    if present {
                        let slot=category==1 ? 0:category==2 ? 1:2
                        occupied[slot] += 1
                        if observedFrames-lastSignal[slot]>441 {alerts[slot] += 1;lastPcmOnset=Double(cursor)/44100};lastSignal[slot]=observedFrames
                        if category==1 || category==2 {if firstPcm==nil {firstPcm=cursor}}
                        if category==2,let at=awaiting {response.append(Double(cursor-at)*1000/44100);awaiting=nil}
                    }
                    if category==1 && !present {silent += 1;maxSilent=max(maxSilent,silent)} else {silent=0}
                    observedFrames += 1
                }
                if block%10==0 {
                    let measure=variant=="A0" ? legacy.measurement:modern.cadence
                    let base=category==4 ? 0.35:category==0 ? 0:variant=="A0" ? Double(legacy.measuredBaseline):measure.baselineInterval
                    let labels=["warning","critical","fault","total"]
                    let occupancy=Dictionary(uniqueKeysWithValues:labels.enumerated().map {($0.element,Double(measure.counts[$0.offset])/Double(measure.windowFrames))})
                    scheduleRows.append(["platform":"Swift HOST","case":c["id"]!,"variant":variant,
                        "monotonic_timestamp_s":now,"pcm_time_s":Double(measure.frames)/44100,"track_id":id,"selected_hazard":id,
                        "physical_threat":d.threatLevel,"evidence_status":d.evidenceState,"baseline_interval_s":base,
                        "scheduled_interval_s":variant=="A0" ? base:measure.scheduledInterval,"occupancy":occupancy,
                        "scheduling_reason":variant=="A0" ? "LEGACY_BASELINE":measure.reason,
                        "safety_override_reason":variant=="A0" ? (category==2 ? "CRITICAL":category==4 ? "FAULT":"NONE"):measure.safetyOverride,
                        "alert_onset_s":firstDesired.map {Double($0)/44100 as Any} ?? NSNull(),"pcm_onset_s":firstPcm.map {Double($0)/44100 as Any} ?? NSNull(),"last_pcm_pulse_onset_s":lastPcmOnset.map {$0 as Any} ?? NSNull(),"audio_generation":restarted.count])
                }
            }
            if awaiting != nil {missed += 1}
            if missed>0 || Double(maxSilent)/44100>2 || response.contains(where:{$0>10}) {violations.append("\(c["id"]!) \(variant): missed=\(missed), silence=\(maxSilent), response=\(response)")}
            let result: [String:Any]=["platform":"Swift HOST","case":c["id"]!,"split":c["split"]!,"variant":variant,
                "pcm_observed_coverage":Double(observedFrames)/Double(blocks*441),"unproduced_pcm_s":Double(blocks*441-observedFrames)/44100,
                "occupancy_denominator":"observed production PCM frames; unproduced output unavailable",
                "occupancy_percent":["warning":Double(occupied[0])*100/Double(observedFrames),"critical":Double(occupied[1])*100/Double(observedFrames),"fault":Double(occupied[2])*100/Double(observedFrames),"total":Double(occupied[3])*100/Double(observedFrames)],
                "sensitivity_occupancy_percent":Dictionary(uniqueKeysWithValues:thresholds.enumerated().map {(String($0.element),Double(sensitivity[$0.offset])*100/Double(observedFrames))}),
                "hazard_alerts_per_minute":Double(alerts[0]+alerts[1])*60/(c["duration_s"] as! Double),"target_switches":switches,
                "time_to_first_alert_ms":firstPcm.map {Double($0-(firstDesired ?? $0))*1000/44100 as Any} ?? NSNull(),
                "critical_preemption_pcm_timeline_ms":quantiles(response),"critical_episodes":episodes,"missed_critical_scheduler":missed,
                "longest_warning_silence_s":Double(maxSilent)/44100,"clipped_samples":clipped,"invalid_samples":invalid,
                "coordinator_overhead_ms":quantiles(decisionTimes),"renderer_with_measurement_overhead_ms":quantiles(renderTimes),
                "conditions":"Synchronous virtual-time production PCM replay. Variable pull sizes model callback fragmentation, not an AudioTrack-style partial-write API; no device latency claim."]
            for row in scheduleRows {
                let payload=try JSONSerialization.data(withJSONObject:row,options:[.sortedKeys])
                print("[HE008_SCHEDULE] "+String(decoding:payload,as:UTF8.self))
            }
            let data=try JSONSerialization.data(withJSONObject:result,options:[.sortedKeys])
            print("[HE008_NATIVE] "+String(decoding:data,as:UTF8.self))
        }}
        XCTAssertTrue(violations.isEmpty,violations.joined(separator:"; "))
    }
}
