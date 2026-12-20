import Foundation
enum HazardPolicy {
 struct MotionEstimate {
  var raw: Float = .nan
  var filtered: Float = 0
  var status = "UNKNOWN"
  var reason = "INSUFFICIENT_HISTORY"
 }
 static func motion(_ times: [Double],_ distances: [Float],_ previous: Float) -> MotionEstimate {
  guard times.count>=2 else { return MotionEstimate() }
  guard times.allSatisfy({$0.isFinite}), distances.allSatisfy({$0.isFinite}), zip(times,times.dropFirst()).allSatisfy({$0.1>$0.0}) else { return MotionEstimate(reason:"INVALID_MEASUREMENT_TIME") }
  let ts=times.map {$0-times[0]};let tm=ts.reduce(0,+)/Double(ts.count);let dm=distances.map {Double($0)}.reduce(0,+)/Double(distances.count)
  let denominator=ts.reduce(0) {$0+($1-tm)*($1-tm)}
  guard denominator>1e-9 else { return MotionEstimate(reason:"UNDERDETERMINED_TIME") }
  let numerator=ts.indices.reduce(0.0) {$0+(ts[$1]-tm)*(Double(distances[$1])-dm)}
  let raw=Float(-numerator/denominator)
  guard raw.isFinite else { return MotionEstimate(reason:"NONFINITE_ESTIMATE") }
  guard times.count>=3 else { return MotionEstimate(raw:raw) }
  let net=distances[0]-distances.last!;let spread=distances.max()!-distances.min()!
  guard spread>=Config.motionDispThresholdCM && abs(net)>=Config.minNetDisplacementCM else { return MotionEstimate(raw:raw,reason:"BELOW_DISPLACEMENT_CONFIRMATION") }
  var filtered=previous==0 ? raw:Config.velocitySmoothing*raw+(1-Config.velocitySmoothing)*previous
  guard filtered.isFinite else { return MotionEstimate(raw:raw,reason:"NONFINITE_ESTIMATE") }
  if abs(filtered)<Config.vzDeadbandCmS { filtered=0 }
  let steps=zip(distances,distances.dropFirst()).map {$0.0-$0.1}
  if steps.contains(where:{$0>0}) && steps.contains(where:{$0<0}) { return MotionEstimate(raw:raw,filtered:filtered,reason:"DIRECTION_REVERSAL_OR_NOISE") }
  if raw>=Config.vzMinApproachCmS && filtered>=Config.vzMinApproachCmS && net>=Config.minNetDisplacementCM { return MotionEstimate(raw:raw,filtered:filtered,status:"CLOSING",reason:"CONFIRMED_CLOSING_TREND") }
  if raw <= -Config.vzMinApproachCmS && filtered <= -Config.vzMinApproachCmS && net <= -Config.minNetDisplacementCM { return MotionEstimate(raw:raw,filtered:filtered,status:"NONCLOSING",reason:"CONFIRMED_RECEDING_TREND") }
  return MotionEstimate(raw:raw,filtered:filtered,reason:"BELOW_VELOCITY_CONFIRMATION")
 }
 static func classify(_ distance: Float,_ closing: Float,_ type: String="OBSTACLE",_ motion: String="UNKNOWN") -> String {
  let metric=distance.isFinite && distance>0
  let dynamic=closing.isFinite && closing>=0
  if (metric && distance<=Config.distCriticalCM) || (dynamic && closing<=Config.ttcCritical) { return "CRITICAL" }
  if type=="SATURATION" { return "CRITICAL" }
  if ["DROP_OFF","OVERHEAD","SATURATION"].contains(type) { return "WARNING" }
  if (metric && distance<Config.distWarningCM) || (dynamic && closing<=Config.ttcWarning) { return "WARNING" }
  return metric && ((motion=="NONCLOSING" && closing == .infinity) || (motion=="CLOSING" && dynamic)) ? "SAFE":"UNKNOWN"
 }
 static func type(_ mode: String) -> String {
  if mode.hasPrefix("CRITICAL_SATURATED") { return "SATURATION" }
  return ["DROP_OFF","OVERHEAD","SATURATION"].first { mode.hasPrefix($0) } ?? "OBSTACLE"
 }
 static func nonmetric(_ scene: ObstacleDetectionResult) -> Bool {
  scene.distCM.isNaN && scene.allObstacles.first.map { $0.distCM.isNaN && type($0.modeText) != "OBSTACLE" } == true
 }
 static func evidence(_ o: SingleObstacle,_ time: Double,_ ttc: Float = .nan,_ v: Float = .nan,_ motion: String="UNKNOWN",_ estimate: MotionEstimate?=nil,_ measurementTime: Double = .nan,_ measurementBasis: String="CALLER_SUPPLIED_UNVERIFIED") -> [String:Any] {
  let metric=o.distCM.isFinite && o.distCM>0
  let level=classify(o.distCM,ttc,type(o.modeText),motion)
  func optional(_ v: Float?) -> Any { v.map { $0 as Any } ?? NSNull() }
  return ["track_id":o.id,"frame_timestamp_s":time,"distance_cm":optional(metric ? o.distCM:nil),
   "raw_estimated_closing_velocity_cm_s":optional(estimate?.raw.isFinite == true ? estimate?.raw:nil),
   "filtered_closing_velocity_cm_s":optional(estimate?.filtered),
   "motion_evidence_reason":estimate?.reason ?? "INSUFFICIENT_HISTORY",
   "frame_timestamp_basis":"HEALTH_MONOTONIC","measurement_timestamp_s":measurementTime.isFinite ? measurementTime as Any:NSNull(),
   "measurement_timestamp_basis":measurementBasis,
   "measurement_basis":metric ? "METRIC_ESTIMATED_UNVERIFIED":"NONMETRIC_CUE",
   "relative_closing_velocity_cm_s":optional(v.isFinite && motion != "UNKNOWN" ? v:nil),"motion_status":motion,
   "closing_time_s":optional(ttc.isFinite && ttc>=0 ? ttc:nil),"closing_status":ttc.isFinite && ttc>=0 ? "CLOSING":motion=="NONCLOSING" && ttc == .infinity ? "NONCLOSING":"UNKNOWN",
   "geometric_collision_time_s":NSNull(),"geometry_applicability":"UNVERIFIED",
   "position_extent":["image_bbox_xywh":[o.bbox.x,o.bbox.y,o.bbox.w,o.bbox.h],"pan":optional(o.pan.isFinite ? o.pan:nil)],
   "path_overlap":"UNKNOWN","hazard_type":type(o.modeText),"numerical_validity":metric ? "VALID":type(o.modeText) != "OBSTACLE" ? "NONMETRIC":"INVALID",
   "visual_observability":"OBSERVABLE","calibration_trust":"UNVERIFIED","motion_uncertainty":"UNKNOWN",
   "uncertainty_provenance":"NOT_QUANTIFIED","physical_level":level=="SAFE" ? "NO_HAZARD_OBSERVED":level,
   "reason_codes":[type(o.modeText) != "OBSTACLE" ? "SPECIAL_"+type(o.modeText):"LEGACY_DISTANCE_OR_CLOSING_POLICY"],"evidence_status":"UNVERIFIED"]
 }
}
