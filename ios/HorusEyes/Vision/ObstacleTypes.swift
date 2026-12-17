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
}


func isRealObstacle(_ obstacle: SingleObstacle) -> Bool {
    !["SAFE", "NO_OBSTACLE", "SENSOR_", "VISUAL_EVIDENCE_DEGRADED"].contains {
        obstacle.modeText.hasPrefix($0)
    }
}
