import Foundation
// Model-independent production postprocessing; no model/calibration replacement.
final class DepthPostprocessor {
 private let gridW: Int; private let gridH: Int
 private let pchip=PchipInterpolator(nodes:Config.calibrationNodes)
 init(gridW: Int,gridH: Int) { self.gridW=gridW;self.gridH=gridH }
    // ── Non-Linear Proximity Mapping (100% Parity with Python dist_to_proximity) ──
    func distToProximity(distCM: Float) -> Float {
        if distCM <= Config.distCriticalCM {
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
    func evaluate(
        rawDisparity: [Float],
        w: Int,
        h: Int,
        meanLuma: Float
    ) -> ObstacleDetectionResult {
        // Step 2: 3-Sector Distance Calculation using 80th percentile of raw disparity (P20 distance)
        let secW = gridW / 3
        var leftRaws = [Float]()
        var centerRaws = [Float]()
        var rightRaws = [Float]()

        let activeY1 = Int(Double(gridH) * 0.15)
        let activeY2 = Int(Double(gridH) * 0.85)

        for y in activeY1..<activeY2 {
            for x in 0..<secW {
                leftRaws.append(rawDisparity[y * gridW + x])
            }
            for x in secW..<(2 * secW) {
                centerRaws.append(rawDisparity[y * gridW + x])
            }
            for x in (2 * secW)..<gridW {
                rightRaws.append(rawDisparity[y * gridW + x])
            }
        }

        let rawL = Self.percentile(leftRaws, 0.80)
        let rawC = Self.percentile(centerRaws, 0.80)
        let rawR = Self.percentile(rightRaws, 0.80)

        let distL = pchip.interpolate(rawL)
        let distC = pchip.interpolate(rawC)
        let distR = pchip.interpolate(rawR)
        let sectorDists: [String: Float] = ["LEFT": distL, "CENTER": distC, "RIGHT": distR]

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
                if val >= Config.saturationRawThreshold {
                    centerSatCount += 1
                }
                centerTotal += 1
            }
        }

        let centerSatRatio = centerTotal > 0 ? Float(centerSatCount) / Float(centerTotal) : 0.0
        if centerSatRatio >= Config.saturationCenterRatio {
            let satDist = Float.nan
            let satBbox = (x: w / 4, y: h / 4, w: w / 2, h: h / 2)
            let satObs = SingleObstacle(
                id: 1, x: w / 2, y: h / 2, bbox: satBbox, pan: 0.0,
                proximity: 1.0, distCM: satDist, modeText: "CRITICAL_SATURATED",
                uncertaintyScore: .nan, isWall: false
            )
            return ObstacleDetectionResult(
                x: w / 2, y: h / 2, bbox: satBbox, pan: 0.0, proximity: 1.0,
                distCM: satDist, modeText: "CRITICAL_SATURATED",
                uncertaintyScore: .nan, isWall: false,
                sectorDists: sectorDists,
                allObstacles: [satObs],
                isZeroLuxBlind: false,
                isOverheadHazard: false,
                isDropOffHazard: false,
                camWidth: w,
                camHeight: h
            )
        }

        // Step 3: Overhead Hazard Check (top 15% ROI)
        var isOverhead = false
        let topCut = max(1, Int(Double(gridH) * Double(Config.topMaskRatio)))
        var topRaws = [Float]()
        for y in 0..<topCut {
            for x in 0..<gridW {
                topRaws.append(rawDisparity[y * gridW + x])
            }
        }
        if !topRaws.isEmpty {
            let topFgRaw = Self.percentile(topRaws, 0.85)
            let topFgDist = pchip.interpolate(topFgRaw)
            let topBgRaw = Self.percentile(topRaws, 0.30)
            let topBgDist = pchip.interpolate(topBgRaw)
            if topFgDist < (topBgDist - Config.overheadDepthDeltaCM) && topFgDist < Config.distWarningCM {
                isOverhead = true
            }
        }

        // Step 4: Drop-Off Hazard Check (bottom 15% ROI)
        var isDropOff = false
        let botCut = Int(Double(gridH) * (1.0 - Double(Config.bottomMaskRatio)))
        var groundRaws = [Float]()
        var aboveGroundRaws = [Float]()
        for y in botCut..<gridH {
            for x in 0..<gridW {
                groundRaws.append(rawDisparity[y * gridW + x])
            }
        }
        let aboveYStart = max(0, botCut - Int(Double(gridH) * 0.05))
        for y in aboveYStart..<botCut {
            for x in 0..<gridW {
                aboveGroundRaws.append(rawDisparity[y * gridW + x])
            }
        }
        if !groundRaws.isEmpty && !aboveGroundRaws.isEmpty {
            let groundMed = Self.median(groundRaws)
            let aboveMed = Self.median(aboveGroundRaws)
            let gradRatio = abs(aboveMed - groundMed) / max(aboveMed, 1.0)
            if gradRatio > Config.dropOffGradientThresh && groundMed < aboveMed * 0.6 {
                isDropOff = true
            }
        }

        // Step 5: Multi-Obstacle Blob Clustering (Connected-Component Search)
        let peakRaw = rawDisparity.max() ?? 200.0
        let clusterThresh = max(Config.baseActivationRaw, peakRaw - 160.0)

        var visited = [Bool](repeating: false, count: gridW * gridH)
        var clusters = [(minX: Int, maxX: Int, minY: Int, maxY: Int, rawVals: [Float])]()

        for y in activeY1..<activeY2 {
            for x in 0..<gridW {
                let idx = y * gridW + x
                if !visited[idx] && rawDisparity[idx] >= clusterThresh {
                    // BFS Flood fill
                    var q = [(x, y)]
                    visited[idx] = true
                    var cMinX = x, cMaxX = x, cMinY = y, cMaxY = y
                    var cVals = [Float]()

                    var head = 0
                    while head < q.count {
                        let (cx, cy) = q[head]
                        head += 1
                        cVals.append(rawDisparity[cy * gridW + cx])
                        cMinX = min(cMinX, cx); cMaxX = max(cMaxX, cx)
                        cMinY = min(cMinY, cy); cMaxY = max(cMaxY, cy)

                        // 4 neighbors
                        let neighbors = [(cx - 1, cy), (cx + 1, cy), (cx, cy - 1), (cx, cy + 1)]
                        for (nx, ny) in neighbors {
                            if nx >= 0 && nx < gridW && ny >= activeY1 && ny < activeY2 {
                                let nIdx = ny * gridW + nx
                                if !visited[nIdx] && rawDisparity[nIdx] >= clusterThresh {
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
            let clDist = pchip.interpolate(clRaw)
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
            if clDist <= Config.distCriticalCM {
                mText = "CRITICAL (\(Int(clDist))cm)"
            } else if clDist <= Config.distDangerCM {
                mText = "DANGER (\(Int(clDist))cm)"
            } else if clDist <= Config.distWarningCM {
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
                uncertaintyScore: .nan,
                isWall: false
            ))
        }

        detectedObstacles.append(contentsOf: SpecialHazards.detect(rawDisparity,gridW,gridH) { self.pchip.interpolate($0) }.map { o in
            let sx=Float(w)/Float(gridW),sy=Float(h)/Float(gridH)
            return SingleObstacle(id:o.id,x:Int(Float(o.x)*sx),y:Int(Float(o.y)*sy),bbox:(Int(Float(o.bbox.x)*sx),Int(Float(o.bbox.y)*sy),Int(Float(o.bbox.w)*sx),Int(Float(o.bbox.h)*sy)),pan:o.pan,proximity:o.proximity,distCM:o.distCM,modeText:o.modeText,uncertaintyScore:o.uncertaintyScore,isWall:false)
        })
        // Primary Obstacle Decision
        let primaryObs: SingleObstacle
        if let first = detectedObstacles.first {
            primaryObs = first
        } else {
            let safeDist = Config.distSafeCM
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
            camHeight: h
        )
    }

    // ── Numerical Utilities ───────────────────────────────────────────────────
    private static func percentile(_ array: [Float], _ p: Float) -> Float {
        guard !array.isEmpty else { return 0.0 }
        let sorted = array.sorted()
        let idx = min(sorted.count - 1, max(0, Int(Float(sorted.count - 1) * p)))
        return sorted[idx]
    }

    private static func median(_ array: [Float]) -> Float {
        Self.percentile(array, 0.50)
    }
}
