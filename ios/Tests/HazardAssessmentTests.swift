import XCTest
@testable import HorusSafety
final class HazardAssessmentTests: XCTestCase {
 func testSharedPolicy() throws {
  let path=URL(fileURLWithPath:#filePath).deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent().appendingPathComponent("tests/he007_hazard_cases.json")
  let root=try JSONSerialization.jsonObject(with:Data(contentsOf:path)) as! [String:Any]
  for c in root["cases"] as! [[String:Any]] {
   let d=(c["distance_cm"] as? NSNumber)?.floatValue ?? Float.nan
   let t=c["closing_time_s"] as? String == "INF" ? Float.infinity : (c["closing_time_s"] as? NSNumber)?.floatValue ?? Float.nan
   XCTAssertEqual(HazardPolicy.classify(d,t,c["type"] as! String,c["motion_status"] as! String),c["expected"] as! String)
  }
 }
 func testGeometryAndDetectorThroughHealthToPCM() throws {
  let path=URL(fileURLWithPath:#filePath).deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent().appendingPathComponent("tests/he007_geometry_cases.json")
  let root=try JSONSerialization.jsonObject(with:Data(contentsOf:path)) as! [String:Any]
  for c in root["cases"] as! [[String:Any]] {
   let r=c["input"] as! [String:Any],expected=c["expected"] as! [String:Any]
   func a(_ k: String)->[Double] { (r[k] as! [NSNumber]).map { $0.doubleValue } }
   let ep=(r["position_error"] as? [NSNumber])?.map { $0.doubleValue },ev=(r["velocity_error"] as? [NSNumber])?.map { $0.doubleValue }
   let out=SweptAABB.evaluate(a("body_min"),a("body_max"),a("obstacle_min"),a("obstacle_max"),a("velocity"),r["horizon"] as! Double,ep,ev,r["provenance"] as? String)
   XCTAssertEqual(out.status,expected["status"] as! String,c["id"] as! String)
   if let time=expected["time"] as? Double { XCTAssertEqual(out.time!,time,accuracy:1e-9) }
  }
  for kind in ["DROP_OFF","OVERHEAD","SATURATION"] {
   let w=80,h=60; var raw=[Float](repeating:135,count:w*h)
   if kind=="DROP_OFF" { for i in 51*w..<raw.count { raw[i]=50 } }
   else if kind=="OVERHEAD" { for y in 0..<9 { for x in 0..<20 { raw[y*w+x]=420 } } }
   else { raw=[Float](repeating:1200,count:w*h) }
   var now=1.0
   let scene=DepthPostprocessor(gridW:w,gridH:h).evaluate(rawDisparity:raw,w:w,h:h,meanLuma:100)
   XCTAssertTrue(scene.allObstacles.contains { HazardPolicy.type($0.modeText)==kind })
   XCTAssertTrue(scene.allObstacles.allSatisfy { HazardPolicy.type($0.modeText) != "OBSTACLE" })
   if kind=="DROP_OFF" {
    var bad=scene
    bad.allObstacles.insert(SingleObstacle(id:99,x:40,y:30,bbox:(20,15,40,30),pan:0,proximity:0,distCM:.nan,modeText:"OBJECT",uncertaintyScore:.nan,isWall:false),at:0)
    XCTAssertEqual(inferenceHealthError(bad),"INFERENCE_ERROR")
   }
   XCTAssertNil(inferenceHealthError(scene)); XCTAssertNil(disparityHealthError(raw,width:w,height:h))
   let kin=KinematicsEngine().compute(obstacleResult:scene,frameId:1,timestamp:now,aeSettleRemaining:0)
   let decision=AuditoryBudgetManager().coordinate(obstacleResult:scene,kinematicsResult:kin)
   let health=SystemHealth(audioEnabled:false,clock:{now}),mailbox=AudioDecisionMailbox()
   health.attachAudio(mailbox)
   XCTAssertTrue(health.cameraFrame(1,now)); XCTAssertTrue(health.finish(health.begin(1,now)!,decision))
   XCTAssertEqual(health.snapshot().phase,.OPERATIONAL)
   XCTAssertTrue(health.output().isActive); XCTAssertFalse(health.output().sensorFault)
   let renderer=HazardPCMRenderer(mailbox:mailbox,sampleRate:44100,clock:{now})
   var left=[Float](repeating:0,count:441),right=left
   left.withUnsafeMutableBufferPointer { l in right.withUnsafeMutableBufferPointer { r in renderer.render(left:l.baseAddress!,right:r.baseAddress!,frames:441) } }
   XCTAssertGreaterThan(left.map(abs).max()!,0.01)
   XCTAssertTrue(JSONSerialization.isValidJSONObject(decision.hazardEvidence))
   print("[HE007_EVIDENCE] "+String(data:try JSONSerialization.data(withJSONObject:decision.hazardEvidence,options:[.sortedKeys]),encoding:.utf8)!)
   if kind=="SATURATION" {
    now+=0.5; XCTAssertEqual(health.output().hazardEvidence["evidence_status"] as? String,"STALE")
    XCTAssertEqual(health.output().threatLevel,"CRITICAL"); now+=0.11
   } else { now+=0.61 }
   _=health.snapshot(); XCTAssertFalse(health.output().isActive)
  }
  XCTAssertEqual(HazardPolicy.type("CRITICAL_SATURATED"),"SATURATION")
  XCTAssertEqual(HazardPolicy.classify(Config.distCriticalCM,.infinity),"CRITICAL")
  XCTAssertEqual(HazardPolicy.classify(Config.distCriticalCM+0.01,.nan),"WARNING")
  XCTAssertEqual(HazardPolicy.classify(260,.infinity),"UNKNOWN")
 }

 func testSharedMotionAndConfig() throws {
  let path=URL(fileURLWithPath:#filePath).deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent().appendingPathComponent("tests/he007_motion_cases.json")
  let root=try JSONSerialization.jsonObject(with:Data(contentsOf:path)) as! [String:Any]
  for sequence in root["sequences"] as! [[String:Any]] {
   let engine=KinematicsEngine()
   for (i,f) in (sequence["frames"] as! [[String:Any]]).enumerated() {
    let z=(f["distance_cm"] as! NSNumber).floatValue,x=f["x"] as! Int,at=f["time_s"] as! Double,observable=f["observable"] as! Bool
    let pan=(f["pan"] as? NSNumber)?.floatValue ?? 0
    let o=SingleObstacle(id:1,x:x,y:100,bbox:(x-25,75,50,50),pan:pan,proximity:0.6,distCM:z,modeText:"OBJECT",uncertaintyScore:.nan,isWall:false)
    let scene=ObstacleDetectionResult(x:x,y:100,bbox:o.bbox,pan:pan,proximity:0.6,distCM:z,modeText:"OBJECT",uncertaintyScore:.nan,isWall:false,sectorDists:["LEFT":350,"CENTER":350,"RIGHT":350],allObstacles:[o],isZeroLuxBlind:false,isOverheadHazard:false,isDropOffHazard:false,camWidth:800,camHeight:480)
    let measurement=f["measurement_time_s"] is NSNull ? Double.nan:((f["measurement_time_s"] as? Double) ?? at)
    let kin=engine.compute(obstacleResult:scene,frameId:UInt64(i+1),timestamp:at,aeSettleRemaining:observable ? 0:1,measurementTimestamp:measurement,measurementTimestampBasis:(f["measurement_basis"] as? String) ?? "SHARED_FIXTURE_SOURCE_TIME")
    let evidence=kin.hazardEvidence.values.first!
    XCTAssertEqual(evidence["motion_status"] as! String,f["motion"] as! String,sequence["id"] as! String)
    XCTAssertEqual(evidence["frame_timestamp_s"] as! Double,at)
    if measurement.isFinite { XCTAssertEqual(evidence["measurement_timestamp_s"] as! Double,measurement) } else { XCTAssertTrue(evidence["measurement_timestamp_s"] is NSNull) }
    for (key,actual) in [("raw_expected","raw_estimated_closing_velocity_cm_s"),("filtered_expected","filtered_closing_velocity_cm_s"),("ttc_expected","closing_time_s")] {
     if let expected=f[key] as? Double { XCTAssertEqual((evidence[actual] as! NSNumber).doubleValue,expected,accuracy:0.001,sequence["id"] as! String) }
    }
    if f["motion"] as! String=="UNKNOWN" { XCTAssertTrue(evidence["relative_closing_velocity_cm_s"] is NSNull) }
    let expected=f["expected"] as! String
    XCTAssertEqual(evidence["physical_level"] as! String,expected=="SAFE" ? "NO_HAZARD_OBSERVED":expected,sequence["id"] as! String)
    if sequence["id"] as! String=="separate_source_and_health_clocks" && f["motion"] as! String=="CLOSING" {
     let h=SystemHealth(audioEnabled:false,clock:{at})
     XCTAssertTrue(h.cameraFrame(1,at))
     let selected=AuditoryBudgetManager().coordinate(obstacleResult:scene,kinematicsResult:kin)
     XCTAssertTrue(h.finish(h.begin(1,at)!,selected))
     XCTAssertEqual(h.output().threatLevel,"CRITICAL");XCTAssertEqual(h.output().hazardEvidence["frame_timestamp_s"] as! Double,at)
    }
    let repeated=engine.compute(obstacleResult:scene,frameId:UInt64(i+1),timestamp:at,aeSettleRemaining:0)
    XCTAssertEqual(repeated.frameTimestamp,kin.frameTimestamp)
   }
  }
  XCTAssertEqual(HazardPolicy.classify(Config.distCriticalCM,.nan),"CRITICAL")
  XCTAssertEqual(HazardPolicy.classify(Config.distWarningCM,.nan),"UNKNOWN")
  XCTAssertEqual(HazardPolicy.classify(300,Config.ttcCritical),"CRITICAL")
  XCTAssertEqual(HazardPolicy.classify(300,Config.ttcWarning),"WARNING")
  let unknownPan=SingleObstacle(id:8,x:40,y:30,bbox:(20,15,40,30),pan:.nan,proximity:1,distCM:35,modeText:"OBJECT",uncertaintyScore:.nan,isWall:false)
  let record=HazardPolicy.evidence(unknownPan,1)
  XCTAssertTrue(JSONSerialization.isValidJSONObject(record))
  XCTAssertTrue((record["position_extent"] as! [String:Any])["pan"] is NSNull)
 }

}
