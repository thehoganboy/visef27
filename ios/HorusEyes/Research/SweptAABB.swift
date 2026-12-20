import Foundation
struct SweptResult { let status: String; let time: Double?; let researchOnly=true }
enum SweptAABB {
 static func evaluate(_ lower: [Double],_ upper: [Double],_ a: [Double],_ b: [Double],_ v: [Double],_ horizon: Double,_ ep: [Double]?,_ ev: [Double]?,_ provenance: String?) -> SweptResult {
  let unavailable=SweptResult(status:"UNAVAILABLE",time:nil)
  guard let ep=ep,let ev=ev,let provenance=provenance,!provenance.isEmpty,horizon.isFinite,horizon>0 else { return unavailable }
  let arrays=[lower,upper,a,b,v,ep,ev]
  guard arrays.allSatisfy({$0.count==3 && $0.allSatisfy({$0.isFinite})}),ep.allSatisfy({$0>=0}),ev.allSatisfy({$0>=0}) else { return unavailable }
  var entry=0.0,exit=horizon
  for i in 0..<3 {
   guard lower[i]<=upper[i],a[i]<=b[i] else { return unavailable }
   let error=ep[i]+ev[i]*horizon,lo=a[i]-error,hi=b[i]+error
   guard error.isFinite,lo.isFinite,hi.isFinite else { return unavailable }
   if v[i]==0 {
    if hi<lower[i] || lo>upper[i] { return SweptResult(status:"NO_INTERSECTION_UNDER_ASSUMPTIONS",time:nil) }
   } else {
    let ta=(lower[i]-hi)/v[i],tb=(upper[i]-lo)/v[i]
    entry=max(entry,min(ta,tb)); exit=min(exit,max(ta,tb))
   }
  }
  return SweptResult(status:entry<=exit ? "POSSIBLE_INTERSECTION":"NO_INTERSECTION_UNDER_ASSUMPTIONS",time:entry<=exit ? entry:nil)
 }
}
