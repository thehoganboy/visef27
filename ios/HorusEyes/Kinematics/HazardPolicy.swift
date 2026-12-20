import Foundation
enum HazardPolicy {
 static func classify(_ distance: Float,_ closing: Float,_ type: String="OBSTACLE") -> String {
  let metric=distance.isFinite && distance>0
  let dynamic=closing.isFinite && closing>=0
  if (metric && distance<=40) || (dynamic && closing<=1) { return "CRITICAL" }
  if ["DROP_OFF","OVERHEAD","SATURATION"].contains(type) { return "WARNING" }
  if (metric && distance<140) || (dynamic && closing<=2.5) { return "WARNING" }
  return metric && !closing.isNaN ? "SAFE":"UNKNOWN"
 }
 static func type(_ mode: String) -> String {
  ["DROP_OFF","OVERHEAD","SATURATION"].first { mode.hasPrefix($0) } ?? "OBSTACLE"
 }
}
