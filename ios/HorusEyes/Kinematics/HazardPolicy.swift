import Foundation
enum HazardPolicy {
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
 static func evidence(_ o: SingleObstacle,_ time: Double,_ ttc: Float = .nan,_ v: Float = .nan,_ motion: String="UNKNOWN") -> [String:Any] {
  let metric=o.distCM.isFinite && o.distCM>0
  let level=classify(o.distCM,ttc,type(o.modeText),motion)
  func optional(_ v: Float?) -> Any { v.map { $0 as Any } ?? NSNull() }
  return ["track_id":o.id,"frame_timestamp_s":time,"distance_cm":optional(metric ? o.distCM:nil),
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
