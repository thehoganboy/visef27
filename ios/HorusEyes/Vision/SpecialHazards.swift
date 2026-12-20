import Foundation
// ROI signs remain unverified; this is the production detector's shared helper.
enum SpecialHazards {
 static func detect(_ raw: [Float],_ w: Int,_ h: Int,_ metric: (Float)->Float) -> [SingleObstacle] {
  guard w>0,h>0,raw.count==w*h,raw.allSatisfy({$0.isFinite && $0>0}) else { return [] }
  let top=max(1,Int(Float(h)*Config.topMaskRatio)),bot=Int(Float(h)*(1-Config.bottomMaskRatio))
  func quantile(_ a: [Float],_ p: Double) -> Float {
   let s=a.sorted(); let x=Double(s.count-1)*p; let i=Int(x)
   return s[i]+(s[min(i+1,s.count-1)]-s[i])*Float(x-Double(i))
  }
  let upper=Array(raw[0..<top*w]),fg=metric(quantile(Array(raw[0..<top*w]),0.85))
  let bg=metric(quantile(upper,0.30)); var out=[SingleObstacle]()
  if fg<bg-Config.overheadDepthDeltaCM && fg<Config.distWarningCM {
   out.append(SingleObstacle(id:-2,x:w/2,y:top/2,bbox:(w/4,0,w/2,top),pan:0,proximity:0.6,distCM:fg,modeText:"OVERHEAD_HAZARD",uncertaintyScore:.nan,isWall:false))
  }
  let a=Array(raw[max(0,bot-max(1,Int(Double(h)*0.05)))*w..<bot*w]),b=Array(raw[bot*w..<raw.count])
  if !a.isEmpty && !b.isEmpty {
   let above=quantile(a,0.5),below=quantile(b,0.5)
   if abs(above-below)/max(above,1)>Config.dropOffGradientThresh && below<above*0.6 {
    out.append(SingleObstacle(id:-1,x:w/2,y:(bot+h)/2,bbox:(w/4,bot,w/2,h-bot),pan:0,proximity:0.6,distCM:.nan,modeText:"DROP_OFF_HAZARD",uncertaintyScore:.nan,isWall:false))
   }
  }
  return out
 }
}
