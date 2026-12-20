import Foundation

// ── Data Structures ────────────────────────────────────────────────────────────
struct SingleObstacle: Identifiable {
    var id: Int
    let x: Int
    let y: Int
    let bbox: (x: Int, y: Int, w: Int, h: Int)
    let pan: Float
    let proximity: Float
    let distCM: Float
    let modeText: String
    let uncertaintyScore: Float
    let isWall: Bool
}

struct ObstacleDetectionResult {
    let x: Int
    let y: Int
    let bbox: (x: Int, y: Int, w: Int, h: Int)
    let pan: Float
    let proximity: Float
    let distCM: Float
    let modeText: String
    let uncertaintyScore: Float
    let isWall: Bool
    let sectorDists: [String: Float]  // "LEFT", "CENTER", "RIGHT"
    var allObstacles: [SingleObstacle]
    let isZeroLuxBlind: Bool
    let isOverheadHazard: Bool
    let isDropOffHazard: Bool
    let camWidth: Int
    let camHeight: Int
    var isValid: Bool = true
    var qualityState = "OBSERVABLE"
    var validityState = "VALID"
    var sourceTrusted = true
}


func isRealObstacle(_ obstacle: SingleObstacle) -> Bool {
    !["SAFE", "NO_OBSTACLE", "SENSOR_", "VISUAL_EVIDENCE_DEGRADED"].contains {
        obstacle.modeText.hasPrefix($0)
    }
}


func inferenceHealthError(_ scene: ObstacleDetectionResult) -> String? {
    if !scene.sourceTrusted || scene.qualityState != "OBSERVABLE" ||
        ["DEGRADED","UNOBSERVABLE","UNKNOWN"].contains(scene.validityState) { return "VISUAL_EVIDENCE" }
    if !scene.isValid || scene.isZeroLuxBlind || (!scene.distCM.isFinite && !HazardPolicy.nonmetric(scene)) || scene.validityState != "VALID" ||
        scene.modeText.hasPrefix("SENSOR_") ||
        ["LEFT","CENTER","RIGHT"].contains(where: { scene.sectorDists[$0]?.isFinite != true }) {
        return "INFERENCE_ERROR"
    }
    return nil
}

// Same invalid-data ratios and corridor region used by HE-002 Python/Android.
func disparityHealthError(_ raw: [Float], width: Int, height: Int) -> String? {
    guard width > 0, height > 0, raw.count == width*height else { return "INFERENCE_ERROR" }
    let top = Int(Double(height)*0.20), bottom = Int(Double(height)*0.75)
    let left = Int(Double(width)*0.04), right = Int(Double(width)*0.96)
    let sectorWidth = (right-left)/3
    let corridorLeft = Int(Double(width)*0.25), corridorRight = Int(Double(width)*0.75)
    var invalid = 0, center = 0, corridor = 0
    for i in raw.indices where !raw[i].isFinite || raw[i] <= 0 {
        invalid += 1
        if i/width >= top && i/width < bottom {
            let x = i%width
            if x >= left+sectorWidth && x < left+2*sectorWidth { center += 1 }
            if x >= corridorLeft && x < corridorRight { corridor += 1 }
        }
    }
    if Double(invalid) > Double(raw.count)*0.15 { return "INFERENCE_ERROR" }
    if Double(center) > Double((bottom-top)*sectorWidth)*0.20 ||
        Double(corridor) > Double((bottom-top)*(corridorRight-corridorLeft))*0.20 { return "VISUAL_EVIDENCE" }
    return nil
}

// Exposure, texture and blur criteria mirror the accepted Python observability policy.
func lumaQuality(_ pixels: [UInt8], width: Int, height: Int) -> String {
    guard width >= 3, height >= 3, pixels.count == width*height else { return "UNKNOWN" }
    let values = pixels.map { Double($0) }
    let n = Double(values.count)
    let mean = values.reduce(0,+)/n
    let variance = values.reduce(0) { $0+($1-mean)*($1-mean) }/n
    let std = sqrt(variance)
    let under = Double(pixels.filter { $0 < 10 }.count)/n
    let over = Double(pixels.filter { $0 > 248 }.count)/n
    if mean < 6 || under > 0.90 || mean > 250 || over > 0.75 ||
        (std < 2 && (mean < 15 || mean > 240)) { return "UNOBSERVABLE" }
    var laps: [Double] = []
    for y in 1..<height-1 {
        for x in 1..<width-1 {
            let i = y*width+x
            laps.append(values[i-1]+values[i+1]+values[i-width]+values[i+width]-4*values[i])
        }
    }
    let lapMean = laps.reduce(0,+)/Double(laps.count)
    let lapVar = laps.reduce(0) { $0+($1-lapMean)*($1-lapMean) }/Double(laps.count)
    let wall = mean >= 30 && mean <= 225 && std >= 2 && std <= 25 && lapVar < 20
    var histogram = [Int](repeating: 0,count: 256)
    pixels.forEach { histogram[Int($0)] += 1 }
    let entropy = -histogram.filter { $0 > 0 }.reduce(0.0) {
        let p = Double($1)/n
        return $0+p*log2(p)
    }
    if mean < 20 || under > 0.50 || over > 0.35 ||
        (!wall && lapVar < 15 && std > 25) ||
        (!wall && entropy < 0.5 && lapVar < 15 && std < 8) { return "DEGRADED" }
    return "OBSERVABLE"
}
