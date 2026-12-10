import Foundation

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
    var componentID: Int? = nil
    var measuredBox: (x: Int, y: Int, w: Int, h: Int)? = nil
}

struct SpatialBin {
    let binId: Int
    let angleMin: Float
    let angleMax: Float
    let angleCenter: Float
    let validRatio: Float
    let rawDepthStatistic: Float
    let distCM: Float
    let isValid: Bool
    let hasObstacle: Bool
    let bodyDistCM: Float
    let groundDistCM: Float
    let overheadDistCM: Float
    var stereoClearanceLowerCM: Float? = nil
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
    var spatialBins: [SpatialBin] = []
    var timestamp: Double = 0.0
    var geometry: DepthGeometry? = nil
    var primaryTrackID: Int? = nil
    var motionCandidates: [SingleObstacle] = []

    init(
        x: Int,
        y: Int,
        bbox: (x: Int, y: Int, w: Int, h: Int),
        pan: Float,
        proximity: Float,
        distCM: Float,
        modeText: String,
        uncertaintyScore: Float,
        isWall: Bool,
        sectorDists: [String: Float],
        allObstacles: [SingleObstacle],
        isZeroLuxBlind: Bool,
        isOverheadHazard: Bool,
        isDropOffHazard: Bool,
        camWidth: Int,
        camHeight: Int,
        isValid: Bool = true,
        spatialBins: [SpatialBin] = [],
        timestamp: Double = 0.0
    ) {
        self.x = x
        self.y = y
        self.bbox = bbox
        self.pan = pan
        self.proximity = proximity
        self.distCM = distCM
        self.modeText = modeText
        self.uncertaintyScore = uncertaintyScore
        self.isWall = isWall
        self.sectorDists = sectorDists
        self.allObstacles = allObstacles
        self.isZeroLuxBlind = isZeroLuxBlind
        self.isOverheadHazard = isOverheadHazard
        self.isDropOffHazard = isDropOffHazard
        self.camWidth = camWidth
        self.camHeight = camHeight
        self.isValid = isValid
        self.spatialBins = spatialBins
        self.timestamp = timestamp
    }
}

struct MiDaSSpatialAnalysis {
    private let pchip = PchipInterpolator(nodes: Config.calibrationNodes)
    let gridW = 48
    let gridH = 64

    func metricDepth(_ disparity: [Float]) -> [Float] { disparity.map { pchip.measure($0) } }

    func distToProximity(distCM: Float) -> Float {
        if distCM < Config.distCriticalCM {
            return 1.0
        } else if distCM < Config.distDangerCM {
            return 0.70 + 0.30 * (Config.distDangerCM - distCM) / (Config.distDangerCM - Config.distCriticalCM)
        } else if distCM < Config.distWarningCM {
            return 0.35 + 0.35 * (Config.distWarningCM - distCM) / (Config.distWarningCM - Config.distDangerCM)
        } else if distCM < Config.distAlertCM {
            return 0.05 + 0.30 * (Config.distAlertCM - distCM) / (Config.distAlertCM - Config.distWarningCM)
        } else {
            return 0.0
        }
    }

    // ── Spatial Engine v8 Multi-Hazard Safety Arbiter ─────────────────────────
    func evaluateSpatialEngineV8(
        rawDisparity: [Float],
        w: Int,
        h: Int,
        meanLuma: Float,
        sourceTimestamp: Double = ProcessInfo.processInfo.systemUptime
    ) -> ObstacleDetectionResult {
        // Giữ bằng chứng vật cản quá gần; miền đo vẫn được kiểm tra riêng khi xác nhận đường đi.
        let rawDisparity = rawDisparity.map { $0.isFinite && $0 > 0 ? $0 : .nan }
        // Step 1: Lens Saturation check (>25% center area >= 800.0 raw)
        let centerBoxX1 = Int(Double(gridW) * 0.25)
        let centerBoxX2 = Int(Double(gridW) * 0.75)
        let centerBoxY1 = Int(Double(gridH) * 0.25)
        let centerBoxY2 = Int(Double(gridH) * 0.75)

        var centerSatCount = 0
        var centerTotal = 0
        var centerValues = [Float]()

        for y in centerBoxY1..<centerBoxY2 {
            for x in centerBoxX1..<centerBoxX2 {
                let val = rawDisparity[y * gridW + x]
                centerValues.append(val)
                if val > Config.saturationRawThreshold {
                    centerSatCount += 1
                }
                centerTotal += 1
            }
        }

        let centerSatRatio = centerTotal > 0 ? Float(centerSatCount) / Float(centerTotal) : 0.0
        if centerSatRatio >= Config.saturationCenterRatio {
            let satDist = pchip.interpolate(Self.percentile(centerValues.filter { $0.isFinite && $0 > Config.saturationRawThreshold }, 0.90))
            let satBbox = (x: w / 4, y: h / 4, w: w / 2, h: h / 2)
            let satObs = SingleObstacle(
                id: 1, x: w / 2, y: h / 2, bbox: satBbox, pan: 0.0,
                proximity: 1.0, distCM: satDist, modeText: "CRITICAL_SATURATED",
                uncertaintyScore: 0.05, isWall: false
            )
            let satBins = computeSpatialBins(rawDisparity: rawDisparity, w: w, h: h, detectedObstacles: [satObs])
            return ObstacleDetectionResult(
                x: w / 2, y: h / 2, bbox: satBbox, pan: 0.0, proximity: 1.0,
                distCM: satDist, modeText: "CRITICAL_SATURATED",
                uncertaintyScore: 0.05, isWall: false,
                sectorDists: ["CENTER": satDist],
                allObstacles: [satObs],
                isZeroLuxBlind: false,
                isOverheadHazard: false,
                isDropOffHazard: false,
                camWidth: w,
                camHeight: h,
                spatialBins: satBins,
                timestamp: sourceTimestamp
            )
        }

        // Step 2: 3-Sector Distance Calculation using 80th percentile of raw disparity (P20 distance)
        let secW = gridW / 3
        var leftRaws = [Float]()
        var centerRaws = [Float]()
        var rightRaws = [Float]()

        let activeY1 = Int(Double(gridH) * 0.15)
        let activeY2 = Int(Double(gridH) * 0.85)

        for y in activeY1..<activeY2 {
            for x in 0..<secW {
                let v = rawDisparity[y * gridW + x]
                if v.isFinite && v > 0 { leftRaws.append(v) }
            }
            for x in secW..<(2 * secW) {
                let v = rawDisparity[y * gridW + x]
                if v.isFinite && v > 0 { centerRaws.append(v) }
            }
            for x in (2 * secW)..<gridW {
                let v = rawDisparity[y * gridW + x]
                if v.isFinite && v > 0 { rightRaws.append(v) }
            }
        }

        let totalExpectedPerSec = secW * (activeY2 - activeY1)
        let minValidPerSec = max(4, Int(Float(totalExpectedPerSec) * 0.15))

        let distL: Float = leftRaws.count >= minValidPerSec ? pchip.measure(Self.percentile(leftRaws, 0.90)) : .nan
        let distC: Float = centerRaws.count >= minValidPerSec ? pchip.measure(Self.percentile(centerRaws, 0.90)) : .nan
        let distR: Float = rightRaws.count >= minValidPerSec ? pchip.measure(Self.percentile(rightRaws, 0.90)) : .nan

        var sectorDists: [String: Float] = [:]
        if distL.isFinite && distL > 0 { sectorDists["LEFT"] = distL }
        if distC.isFinite && distC > 0 { sectorDists["CENTER"] = distC }
        if distR.isFinite && distR > 0 { sectorDists["RIGHT"] = distR }

        // Step 3: Overhead Hazard Check (top 15% ROI, Evidence Quality Guard)
        var isOverhead = false
        let topCut = max(1, Int(Double(gridH) * Double(Config.topMaskRatio)))
        var topRaws = [Float]()
        for y in 0..<topCut {
            for x in 0..<gridW {
                let v = rawDisparity[y * gridW + x]
                if v.isFinite && v > 0 { topRaws.append(v) }
            }
        }
        let totalTopSamples = topCut * gridW
        let minValidTop = max(10, Int(Double(totalTopSamples) * 0.25))
        if topRaws.count >= minValidTop {
            let topFgRaw = Self.percentile(topRaws, 0.85)
            let topBgRaw = Self.percentile(topRaws, 0.30)
            if topFgRaw.isFinite && topBgRaw.isFinite {
                let topFgDist = topFgRaw >= Config.calibrationNodes.last!.0 ? pchip.interpolate(topFgRaw) : pchip.measure(topFgRaw)
                let topBgDist = pchip.measure(topBgRaw)
                if topFgDist.isFinite && topBgDist.isFinite && topFgDist < (topBgDist - Config.overheadDepthDeltaCM) && topFgDist < Config.distWarningCM {
                    isOverhead = true
                }
            }
        }

        // Step 4: Drop-Off Hazard Check (bottom 15% ROI, P1-D: Robust Ground Evidence Quality Guard)
        var isDropOff = false
        let botCut = Int(Double(gridH) * (1.0 - Double(Config.bottomMaskRatio)))
        var groundRaws = [Float]()
        var aboveGroundRaws = [Float]()
        for y in botCut..<gridH {
            for x in 0..<gridW {
                let v = rawDisparity[y * gridW + x]
                if v.isFinite && v > 0 { groundRaws.append(v) }
            }
        }
        let aboveYStart = max(0, botCut - Int(Double(gridH) * 0.05))
        for y in aboveYStart..<botCut {
            for x in 0..<gridW {
                let v = rawDisparity[y * gridW + x]
                if v.isFinite && v > 0 { aboveGroundRaws.append(v) }
            }
        }
        let totalGroundSamples = (gridH - botCut) * gridW
        let totalAboveSamples = (botCut - aboveYStart) * gridW
        let minValidGround = max(10, Int(Double(totalGroundSamples) * 0.25))
        let minValidAbove = max(6, Int(Double(totalAboveSamples) * 0.25))

        // P1-D: Do not evaluate drop-off gradient unless BOTH ground regions meet required observation quality.
        // Insufficient or all-NaN ground evidence must be treated as UNKNOWN, never as confirmed drop-off.
        if groundRaws.count >= minValidGround && aboveGroundRaws.count >= minValidAbove {
            let groundMed = Self.median(groundRaws)
            let aboveMed = Self.median(aboveGroundRaws)
            if groundMed.isFinite && aboveMed.isFinite && groundMed > 0 && aboveMed > 0 {
                let gradRatio = abs(aboveMed - groundMed) / max(aboveMed, 1.0)
                if gradRatio > Config.dropOffGradientThresh && groundMed < aboveMed * 0.6 {
                    isDropOff = true
                }
            }
        }

        // Step 5: Multi-Obstacle Blob Clustering (Connected-Component Search)
        let peakRaw = rawDisparity.reduce(200.0 as Float) { $1.isFinite && $1 > $0 ? $1 : $0 }
        let clusterThresh = max(Config.baseActivationRaw, peakRaw - 160.0)

        var visited = [Bool](repeating: false, count: gridW * gridH)
        var clusters = [(minX: Int, maxX: Int, minY: Int, maxY: Int, rawVals: [Float])]()

        for y in activeY1..<activeY2 {
            for x in 0..<gridW {
                let idx = y * gridW + x
                let v = rawDisparity[idx]
                if !visited[idx] && v.isFinite && v >= clusterThresh {
                    // BFS Flood fill
                    var q = [(x, y)]
                    visited[idx] = true
                    var cMinX = x, cMaxX = x, cMinY = y, cMaxY = y
                    var cVals = [Float]()

                    var head = 0
                    while head < q.count {
                        let (cx, cy) = q[head]
                        head += 1
                        let qv = rawDisparity[cy * gridW + cx]
                        if qv.isFinite && qv > 0 {
                            cVals.append(qv)
                        }
                        cMinX = min(cMinX, cx); cMaxX = max(cMaxX, cx)
                        cMinY = min(cMinY, cy); cMaxY = max(cMaxY, cy)

                        // 4 neighbors
                        let neighbors = [(cx - 1, cy), (cx + 1, cy), (cx, cy - 1), (cx, cy + 1)]
                        for (nx, ny) in neighbors {
                            if nx >= 0 && nx < gridW && ny >= activeY1 && ny < activeY2 {
                                let nIdx = ny * gridW + nx
                                let nv = rawDisparity[nIdx]
                                if !visited[nIdx] && nv.isFinite && nv >= clusterThresh {
                                    visited[nIdx] = true
                                    q.append((nx, ny))
                                }
                            }
                        }
                    }

                    // Keep clusters that are substantial or slender vertical objects
                    let cW = cMaxX - cMinX + 1
                    let cH = cMaxY - cMinY + 1
                    let isSlender = (cH >= 6 && cW >= 1)
                    if cVals.count >= 4 || isSlender {
                        clusters.append((cMinX, cMaxX, cMinY, cMaxY, cVals))
                    }
                }
            }
        }

        // Sort clusters by peak proximity (highest disparity first)
        clusters.sort { c1, c2 in
            let p1 = Self.percentile(c1.rawVals, 0.90)
            let p2 = Self.percentile(c2.rawVals, 0.90)
            return p1 > p2
        }

        var detectedObstacles = [SingleObstacle]()
        for (idx, cl) in clusters.prefix(3).enumerated() {
            let clRaw = Self.percentile(cl.rawVals, 0.90)
            let clDist = clRaw >= Config.calibrationNodes.last!.0 ? pchip.interpolate(clRaw) : pchip.measure(clRaw)
            guard clDist.isFinite else { continue }
            let clProx = distToProximity(distCM: clDist)

            let centerX = (cl.minX + cl.maxX) / 2
            let centerY = (cl.minY + cl.maxY) / 2
            let pan = (Float(centerX) - Float(gridW) / 2.0) / (Float(gridW) / 2.0)

            let screenX = Int(Float(cl.minX) / Float(gridW) * Float(w))
            let screenY = Int(Float(cl.minY) / Float(gridH) * Float(h))
            let screenW = max(50, Int(Float(cl.maxX - cl.minX + 1) / Float(gridW) * Float(w)))
            let screenH = max(50, Int(Float(cl.maxY - cl.minY + 1) / Float(gridH) * Float(h)))
            let bbox = (x: screenX, y: screenY, w: screenW, h: screenH)

            let mText: String
            if clDist < Config.distCriticalCM {
                mText = "CRITICAL (\(Int(clDist))cm)"
            } else if clDist < Config.distDangerCM {
                mText = "DANGER (\(Int(clDist))cm)"
            } else if clDist < Config.distWarningCM {
                mText = "WARNING (\(Int(clDist))cm)"
            } else {
                mText = "CAUTION (\(Int(clDist))cm)"
            }

            detectedObstacles.append(SingleObstacle(
                id: idx + 1,
                x: screenX + screenW / 2,
                y: screenY + screenH / 2,
                bbox: bbox,
                pan: pan,
                proximity: clProx,
                distCM: clDist,
                modeText: mText,
                uncertaintyScore: 0.12,
                isWall: false,
                measuredBox: (x: screenX, y: screenY,
                    w: max(1, Int(Float(cl.maxX - cl.minX + 1) / Float(gridW) * Float(w))),
                    h: max(1, Int(Float(cl.maxY - cl.minY + 1) / Float(gridH) * Float(h))))
            ))
        }

        // Primary Obstacle Decision
        let primaryObs: SingleObstacle
        if let first = detectedObstacles.first {
            primaryObs = first
        } else {
            let safeDist = distC
            let dummyBbox = (x: w / 4, y: h / 4, w: w / 2, h: h / 2)
            primaryObs = SingleObstacle(
                id: 1, x: w / 2, y: h / 2, bbox: dummyBbox, pan: 0.0,
                proximity: 0.0, distCM: safeDist, modeText: "SAFE (Clear Path)",
                uncertaintyScore: 0.05, isWall: false
            )
        }

        var modeText = primaryObs.modeText
        if isOverhead {
            modeText = "OVERHEAD_HAZARD"
        } else if isDropOff {
            modeText = "DROP_OFF_HAZARD"
        } else if primaryObs.distCM > Config.distSafeCM {
            modeText = "SAFE (Clear Path)"
        }

        let bins = computeSpatialBins(rawDisparity: rawDisparity, w: w, h: h, detectedObstacles: detectedObstacles)
        let validBinsCount = bins.filter { $0.isValid }.count
        let isResultValid = validBinsCount >= 3 || detectedObstacles.contains { $0.distCM.isFinite && $0.distCM > 0 }

        return ObstacleDetectionResult(
            x: primaryObs.x,
            y: primaryObs.y,
            bbox: primaryObs.bbox,
            pan: primaryObs.pan,
            proximity: primaryObs.proximity,
            distCM: primaryObs.distCM,
            modeText: modeText,
            uncertaintyScore: primaryObs.uncertaintyScore,
            isWall: primaryObs.isWall,
            sectorDists: sectorDists,
            allObstacles: detectedObstacles,
            isZeroLuxBlind: false,
            isOverheadHazard: isOverhead,
            isDropOffHazard: isDropOff,
            camWidth: w,
            camHeight: h,
            isValid: isResultValid,
            spatialBins: bins,
            timestamp: sourceTimestamp
        )
    }

    // ── Numerical Utilities ───────────────────────────────────────────────────
    private static func percentile(_ array: [Float], _ p: Float) -> Float {
        let valid = array.filter { $0.isFinite && $0 > 0 }
        guard !valid.isEmpty else { return .nan }
        let sorted = valid.sorted()
        let idx = min(sorted.count - 1, max(0, Int(Float(sorted.count - 1) * p)))
        return sorted[idx]
    }

    private static func median(_ array: [Float]) -> Float {
        Self.percentile(array, 0.50)
    }

    func computeSpatialBins(
        rawDisparity: [Float],
        w: Int,
        h: Int,
        detectedObstacles: [SingleObstacle] = [],
        numBins: Int = 24,
        hfovDeg: Float = 65.0
    ) -> [SpatialBin] {
        let rawDisparity = rawDisparity.map { pchip.contains($0) ? $0 : .nan }
        let cx = Float(w) / 2.0
        let halfFov = hfovDeg / 2.0
        let fx = cx / tan(halfFov * .pi / 180.0)

        // Multi-band vertical boundaries in 48x64 disparity grid
        let cy1B = Int(Float(gridH) * 0.20) // ~12
        let cy2B = Int(Float(gridH) * 0.65) // ~41
        let cy1G = Int(Float(gridH) * 0.65) // ~41
        let cy2G = Int(Float(gridH) * 0.85) // ~54
        let cy1O = 0
        let cy2O = Int(Float(gridH) * 0.20) // ~12

        let colsPerBin = max(1, gridW / numBins) // 48 / 24 = 2 columns per bin
        let binW = Float(w) / Float(numBins)

        var bins: [SpatialBin] = []

        for i in 0..<numBins {
            let x1 = Int(round(Float(i) * binW))
            let x2 = max(x1 + 1, min(w, Int(round(Float(i + 1) * binW))))

            let angMin = atan2(Float(x1) - cx, fx) * 180.0 / .pi
            let angMax = atan2(Float(x2) - cx, fx) * 180.0 / .pi
            let angCenter = (angMin + angMax) / 2.0

            let gx1 = i * colsPerBin
            let gx2 = min(gridW, (i + 1) * colsPerBin)

            var validRatio: Float = 0.0
            var rawP80: Float = .nan
            var bodyDistCM: Float = .nan
            var groundDistCM: Float = .nan
            var overheadDistCM: Float = .nan
            var distCM: Float = .nan
            var isValid = false

            // 1. Body band [0.20h, 0.65h]
            var bodySamples: [Float] = []
            var totalBody = 0
            for y in cy1B..<cy2B {
                for x in gx1..<gx2 {
                    totalBody += 1
                    let v = rawDisparity[y * gridW + x]
                    if v.isFinite && v > 0 {
                        bodySamples.append(v)
                    }
                }
            }
            validRatio = totalBody > 0 ? Float(bodySamples.count) / Float(totalBody) : 0.0
            if validRatio >= 0.35 && !bodySamples.isEmpty {
                rawP80 = Self.percentile(bodySamples, 0.80)
                bodyDistCM = pchip.measure(rawP80)
                distCM = bodyDistCM
                isValid = bodyDistCM.isFinite && bodyDistCM > 0
            }

            // 2. Ground band [0.65h, 0.85h]
            var groundSamples: [Float] = []
            var totalGround = 0
            for y in cy1G..<cy2G {
                for x in gx1..<gx2 {
                    totalGround += 1
                    let v = rawDisparity[y * gridW + x]
                    if v.isFinite && v > 0 {
                        groundSamples.append(v)
                    }
                }
            }
            if totalGround > 0 && Float(groundSamples.count) / Float(totalGround) >= 0.35 && !groundSamples.isEmpty {
                let gP80 = Self.percentile(groundSamples, 0.80)
                groundDistCM = pchip.measure(gP80)
            }

            // 3. Overhead band [0.0h, 0.20h]
            var overheadSamples: [Float] = []
            var totalOverhead = 0
            for y in cy1O..<cy2O {
                for x in gx1..<gx2 {
                    totalOverhead += 1
                    let v = rawDisparity[y * gridW + x]
                    if v.isFinite && v > 0 {
                        overheadSamples.append(v)
                    }
                }
            }
            if totalOverhead > 0 && Float(overheadSamples.count) / Float(totalOverhead) >= 0.35 && !overheadSamples.isEmpty {
                let oP80 = Self.percentile(overheadSamples, 0.80)
                overheadDistCM = pchip.measure(oP80)
            }

            // Obstacle overlap
            var hasObs = false
            for obs in detectedObstacles {
                let ox1 = obs.bbox.x
                let ox2 = obs.bbox.x + obs.bbox.w
                if !(x2 <= ox1 || x1 >= ox2) {
                    hasObs = true
                    break
                }
            }

            bins.append(SpatialBin(
                binId: i,
                angleMin: round(angMin * 100) / 100,
                angleMax: round(angMax * 100) / 100,
                angleCenter: round(angCenter * 100) / 100,
                validRatio: round(validRatio * 1000) / 1000,
                rawDepthStatistic: rawP80,
                distCM: distCM,
                isValid: isValid,
                hasObstacle: hasObs,
                bodyDistCM: bodyDistCM,
                groundDistCM: groundDistCM,
                overheadDistCM: overheadDistCM
            ))
        }

        return bins
    }
}

// Chiếu bề rộng hành lang 55 cm theo cự ly; không dùng khung vẽ đã nới rộng.
func walkingCorridorIntersects(_ object: SingleObstacle, in observation: ObstacleDetectionResult,
                              lateralSweepPixels: Double = 0) -> Bool {
    guard object.distCM.isFinite, object.distCM > 0, observation.camWidth > 0 else { return true }
    let cx = Double(observation.geometry?.cx ?? Float(observation.camWidth) / 2)
    let fx = Double(observation.geometry?.fx ?? Float(cx / tan(32.5 * Double.pi / 180)))
    guard fx.isFinite, fx > 0 else { return true }
    let half = fx * 27.5 / Double(object.distCM)
    let box = object.measuredBox ?? object.bbox
    return Double(box.x + box.w) + max(0, lateralSweepPixels) >= cx - half &&
        Double(box.x) + min(0, lateralSweepPixels) <= cx + half
}

// Tách ứng viên xa trên depth map đã hiệu chuẩn. Không dùng điểm ngoài miền đo làm nền.
func distantMotionCandidates(frame: DepthFrame, observation: ObstacleDetectionResult) -> [SingleObstacle] {
    let w = frame.width, h = frame.height
    guard frame.source == .midas, frame.error == nil, w >= 8, h >= 8,
          observation.camWidth > 0, observation.camHeight > 0,
          frame.centimeters.count == w * h else { return [] }
    let y0 = h / 5, y1 = h * 65 / 100
    let values = frame.centimeters
    var visited = [Bool](repeating: false, count: values.count)
    var result: [SingleObstacle] = []
    func usable(_ i: Int) -> Bool { values[i].isFinite && values[i] >= 150 && values[i] < 350 }
    for y in y0..<y1 {
        for x in 0..<w {
            let seed = y * w + x
            guard usable(seed), !visited[seed] else { continue }
            var q = [seed], head = 0, boundary = 0
            visited[seed] = true
            while head < q.count {
                let i = q[head]; head += 1
                let ix = i % w, iy = i / w
                for (nx, ny) in [(ix-1,iy),(ix+1,iy),(ix,iy-1),(ix,iy+1)] where nx >= 0 && nx < w && ny >= y0 && ny < y1 {
                    let j = ny*w+nx
                    if values[j].isFinite && values[j] <= 350 && values[j] - values[i] >= max(25, values[i]*0.15) { boundary += 1 }
                    if usable(j) && !visited[j] && abs(values[j]-values[i]) <= max(12,values[i]*0.08)
                        && abs(values[j]-values[seed]) <= max(20,values[seed]*0.12) {
                        visited[j] = true; q.append(j)
                    }
                }
            }
            guard q.count >= 6, q.count <= w*(y1-y0)/3, boundary >= 4 else { continue }
            let xs = q.map { $0 % w }, ys = q.map { $0 / w }
            let sx = Double(observation.camWidth)/Double(w), sy = Double(observation.camHeight)/Double(h)
            let bx = Int(Double(xs.min()!) * sx), by = Int(Double(ys.min()!) * sy)
            let bw = max(1,Int(Double(xs.max()!-xs.min()!+1)*sx)), bh = max(1,Int(Double(ys.max()!-ys.min()!+1)*sy))
            let box = (x: bx,y: by,w: bw,h: bh)
            let d = q.map { values[$0] }.sorted()[q.count/10]
            let pan = Float(Double(bx+bw/2)/Double(observation.camWidth)*2-1)
            let overlapsNear = observation.allObstacles.contains { near in
                let n = near.measuredBox ?? near.bbox
                let sharedWidth = max(0, min(bx+bw,n.x+n.w) - max(bx,n.x))
                let sharedHeight = max(0, min(by+bh,n.y+n.h) - max(by,n.y))
                if !Config.refinedTTC { return sharedWidth > 0 && sharedHeight > 0 }
                return abs(near.distCM - d) <= max(20, d * 0.12) &&
                    2 * sharedWidth * sharedHeight >= min(bw * bh, max(1, n.w * n.h))
            }
            if !overlapsNear {
                result.append(SingleObstacle(id: 1000+seed,x:bx+bw/2,y:by+bh/2,bbox:box,pan:pan,
                    proximity:0,distCM:d,modeText:"MOTION_CANDIDATE",uncertaintyScore:0.25,isWall:false,
                    measuredBox:box))
            }
        }
    }
    return Array(result.sorted { $0.distCM < $1.distCM }.prefix(Config.refinedTTC ? 48 : 3))
}

func supportedBinDistance(_ bins: [SpatialBin], at angle: Double, corridorAware: Bool) -> Double? {
    var corridor = 0.0, core = 0.0
    var rayObserved = false
    var near = Double.infinity
    for bin in bins where bin.isValid && bin.distCM.isFinite && bin.distCM > 0 {
        let lower = Double(bin.angleMin), upper = Double(bin.angleMax)
        let overlap = max(0, min(upper, angle + 5) - max(lower, angle - 5))
        guard overlap > 0 else { continue }
        rayObserved = rayObserved || (lower <= angle && upper >= angle)
        corridor += overlap
        core += max(0, min(upper, angle + 2.5) - max(lower, angle - 2.5))
        near = min(near, Double(bin.distCM))
    }
    let localCoverage = corridorAware && Config.refinedCoverage
    if localCoverage && !rayObserved { return nil }
    return corridor >= (localCoverage ? 7.0 : 7.5) && core >= (localCoverage ? 4.0 : 4.5) && near.isFinite ? near : nil
}

func localForwardSupport(_ bins: [SpatialBin]) -> Bool {
    supportedBinDistance(bins, at: 0, corridorAware: true) != nil
}

func confirmedStop(_ observation: ObstacleDetectionResult, kinematics: KinematicsResult,
                   advisory: DirectionalAdvisory) -> Bool {
    guard observation.isValid, !observation.isZeroLuxBlind, advisory.status == .stop else { return false }
    return observation.isOverheadHazard || observation.isDropOffHazard ||
        advisory.reasonCode == "DYNAMIC_COLLISION_RISK" ||
        (kinematics.threatLevel == "CRITICAL" &&
            (advisory.reasonCode == "CRITICAL_OBSTACLE" || advisory.reasonCode == "CORRIDOR_OBSTRUCTED"))
}

extension WarningTermination {
    mutating func evaluate(at time: Double, observation: ObstacleDetectionResult, kinematics: KinematicsResult,
                           advisory: DirectionalAdvisory, valid: Bool, sectors: [Float?],
                           verified: Bool = true, corridorAware: Bool = false) -> Decision {
        var observed = Set(kinematics.candidates(in: observation).filter {
            (!corridorAware || walkingCorridorIntersects($0, in: observation) || kinematics.crossingIDs.contains($0.id)) &&
            ($0.distCM < Config.distWarningCM || (kinematics.perObjectTTC != nil ? kinematics.ttc(for: $0, in: observation) <= Config.ttcWarning : $0.id == observation.primaryTrackID && kinematics.primaryTTC <= Config.ttcWarning))
        }.map(\.id))
        if observation.isOverheadHazard || observation.isDropOffHazard ||
            (observed.isEmpty && confirmedStop(observation, kinematics: kinematics, advisory: advisory)) {
            observed.insert(-1)
        }
        let centerClear = sectors.count == 5 && (sectors[2] ?? 0) >= Config.distWarningCM
        return update(at: time, valid: valid, observedIDs: observed,
            trackingHazard: kinematics.hazardState == "COASTING_HAZARD",
            corridorClear: centerClear && advisory.reasonCode == "AVAILABLE_FORWARD", verified: verified)
    }
}

// Bằng chứng vật cản hiện tại được dùng cho cảnh báo ngay cả khi chưa xác nhận hướng đi.
func currentCloseHazard(_ observation: ObstacleDetectionResult) -> Bool {
    observation.isValid && !observation.isZeroLuxBlind && observation.allObstacles.contains {
        $0.distCM.isFinite && $0.distCM > 0 && $0.distCM < Config.distDangerCM
    }
}
