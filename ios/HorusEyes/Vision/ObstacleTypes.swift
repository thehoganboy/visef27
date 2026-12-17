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
    if !scene.sourceTrusted || ["DEGRADED","UNOBSERVABLE","UNKNOWN"].contains(scene.qualityState) ||
        ["DEGRADED","UNOBSERVABLE","UNKNOWN"].contains(scene.validityState) { return "VISUAL_EVIDENCE" }
    if !scene.isValid || scene.isZeroLuxBlind || !scene.distCM.isFinite || scene.validityState != "VALID" ||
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
