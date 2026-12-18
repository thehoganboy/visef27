// HorusEyes 2.0 — DepthEngine.swift
// ════════════════════════════════════════════════════════════════════════════════
// Core ML Apple Neural Engine Depth Estimation + Spatial Engine v8 Safety Pipeline
// High-Precision Multi-Obstacle Tracking & Non-Linear Proximity Acoustic Mapping
// ════════════════════════════════════════════════════════════════════════════════

import Foundation
import CryptoKit
import CoreML
import Vision
import Accelerate
import CoreVideo
import QuartzCore

// ── Depth Engine ───────────────────────────────────────────────────────────────
final class DepthEngine: ObservableObject {
    @Published var lastResult: ObstacleDetectionResult?
    @Published var inferenceLatencyMs: Float = 0.0

    private var nextModelAttempt: Double = 0
    private var fixedModelBlock: String?
    private var mlModel: MLModel?
    private var vnModel: VNCoreMLModel?
    private let pchip: PchipInterpolator

    // Grid Dimensions for Processing (4:3 Landscape aspect ratio)
    private let gridW = 64
    private let gridH = 48

    init() {
        self.pchip = PchipInterpolator(nodes: Config.calibrationNodes)
        // Model loading belongs to the inference owner, after the watchdog starts.
    }

    // ── Setup Core ML (computeUnits = .all for 16-core Apple Neural Engine) ────
    private func setupCoreMLModel() {
        guard let manifestURL = Bundle.main.url(forResource: "DepthModel.manifest", withExtension: "json"),
              let manifestData = try? Data(contentsOf: manifestURL),
              let manifest = (try? JSONSerialization.jsonObject(with: manifestData)) as? [String:Any],
              let pins = manifest["ios_approved_metadata_sha256"] as? [String:String],
              let metadataURL = Bundle.main.url(forResource: "DepthModel.metadata", withExtension: "json"),
              let data = try? Data(contentsOf: metadataURL),
              let metadata = (try? JSONSerialization.jsonObject(with: data)) as? [String:Any],
              let kind = metadata["artifact_kind"] as? String,
              ["mlpackage", "mlmodelc"].contains(kind),
              pins[kind] == digest(data),
              let shape = metadata["input_shape"] as? [Int], shape.count == 4,
              shape[0] == 1, shape[1] == 3,
              let modelURL = Bundle.main.url(forResource: "DepthModel", withExtension: kind),
              verifyArtifact(modelURL, metadata: metadata) else {
            fixedModelBlock = "APPROVED_MODEL_UNAVAILABLE"
            print("[CoreML] DEGRADED: approved model and exact artifact metadata required")
            return
        }
        let configuration = MLModelConfiguration()
        configuration.computeUnits = .all
        configuration.allowLowPrecisionAccumulationOnGPU = true

        do {
            let compiled = kind == "mlmodelc" ? modelURL : try MLModel.compileModel(at: modelURL)
            loadModel(at: compiled, configuration: configuration, width: shape[3], height: shape[2])
        } catch {
            print("[CoreML] Model compilation failed: " + String(describing: error))
        }
    }

    private func digest(_ data: Data) -> String {
        SHA256.hash(data: data).map { String(format: "%02x",$0) }.joined()
    }

    private func verifyArtifact(_ root: URL, metadata: [String:Any]) -> Bool {
        let keys: Set<URLResourceKey> = [.isRegularFileKey, .isDirectoryKey, .isSymbolicLinkKey]
        let rootURL = root.standardizedFileURL
        guard (try? rootURL.resourceValues(forKeys: keys))?.isSymbolicLink == false,
              let files = metadata["files"] as? [String:String], !files.isEmpty else { return false }
        var failed = false
        guard let walker = FileManager.default.enumerator(at: rootURL, includingPropertiesForKeys: Array(keys),
                    options: [], errorHandler: { _, _ in failed = true; return false }) else { return false }
        var seen = Set<String>()
        let prefix = rootURL.path + "/"
        for case let file as URL in walker {
            guard file.path.hasPrefix(prefix), let values = try? file.resourceValues(forKeys: keys),
                  values.isSymbolicLink == false else { return false }
            if values.isDirectory == true { continue }
            let relative = String(file.path.dropFirst(prefix.count))
            guard values.isRegularFile == true, let expected = files[relative],
                  let data = try? Data(contentsOf: file, options: .mappedIfSafe),
                  digest(data) == expected else { return false }
            seen.insert(relative)
        }
        return !failed && seen == Set(files.keys)
    }

    private func loadModel(at url: URL, configuration: MLModelConfiguration, width: Int, height: Int) {
        do {
            let model = try MLModel(contentsOf: url, configuration: configuration)
            let inputs = model.modelDescription.inputDescriptionsByName
            guard inputs.count == 1, let image = inputs["x"]?.imageConstraint,
                  image.pixelsWide == width, image.pixelsHigh == height else {
                fixedModelBlock = "MODEL_SIGNATURE_INVALID"
                print("[CoreML] Model image input differs from approved metadata")
                return
            }
            self.mlModel = model
            self.vnModel = try VNCoreMLModel(for: model)
            print("[HorusEyes] Core ML DepthModel loaded successfully on Apple Neural Engine.")
        } catch {
            print("[HorusEyes] Failed to load Core ML model: \(error)")
        }
    }

    // ── Primary Pipeline Execution ────────────────────────────────────────────
    func processFrame(
        pixelBuffer: CVPixelBuffer,
        frameId: UInt64,
        aeSettleFramesRemaining: Int,
        meanLuma: Float,
        isZeroLuxBlind: Bool
    ) -> ObstacleDetectionResult {
        let startTime = CACurrentMediaTime()
        let width = CVPixelBufferGetWidth(pixelBuffer)
        let height = CVPixelBufferGetHeight(pixelBuffer)

        // Step 0: Immediate Zero-Lux Blind check (Sensor Fault Mode)
        if isZeroLuxBlind {
            let blindResult = ObstacleDetectionResult(
                x: width / 2, y: height / 2,
                bbox: (x: width / 4, y: height / 4, w: width / 2, h: height / 2),
                pan: 0.0, proximity: 1.0, distCM: 0.0,
                modeText: "SENSOR_BLIND (0-Lux)",
                uncertaintyScore: 0.95, isWall: false,
                sectorDists: ["LEFT": 0.0, "CENTER": 0.0, "RIGHT": 0.0],
                allObstacles: [],
                isZeroLuxBlind: true,
                isOverheadHazard: false,
                isDropOffHazard: false,
                camWidth: width,
                camHeight: height
            )
            DispatchQueue.main.async { self.lastResult = blindResult }
            return blindResult
        }

        let quality = visualQuality(pixelBuffer)
        guard quality == "OBSERVABLE" else {
            var result = unavailable(width: width,height: height)
            result.qualityState = quality
            return result
        }
        if vnModel == nil && fixedModelBlock == nil && startTime >= nextModelAttempt {
            setupCoreMLModel()
            nextModelAttempt = CACurrentMediaTime()+Config.healthRetry
        }
        // Frames during the retry interval must not postpone the next attempt.
        guard vnModel != nil else { return unavailable(width: width,height: height) }
        guard let rawDisparity = inferDisparity(pixelBuffer: pixelBuffer),
              disparityHealthError(rawDisparity,width: gridW,height: gridH) == nil else {
            vnModel = nil
            mlModel = nil
            nextModelAttempt = CACurrentMediaTime()+Config.healthRetry
            return unavailable(width: width,height: height)
        }

        // Execute Spatial Engine v8 Rules
        let result = evaluateSpatialEngineV8(
            rawDisparity: rawDisparity.map {
                $0.isNaN ? 175 : $0 == .infinity ? 1200 : $0 == -.infinity ? 135 : $0
            },
            w: width,
            h: height,
            meanLuma: meanLuma
        )

        let elapsedMs = Float((CACurrentMediaTime() - startTime) * 1000.0)
        DispatchQueue.main.async {
            self.inferenceLatencyMs = elapsedMs
            self.lastResult = result
        }

        return result
    }

    private func visualQuality(_ buffer: CVPixelBuffer) -> String {
        CVPixelBufferLockBaseAddress(buffer,.readOnly)
        defer { CVPixelBufferUnlockBaseAddress(buffer,.readOnly) }
        guard let base = CVPixelBufferGetBaseAddressOfPlane(buffer,0) else { return "UNKNOWN" }
        let width = CVPixelBufferGetWidthOfPlane(buffer,0)
        let height = CVPixelBufferGetHeightOfPlane(buffer,0)
        guard width > 0 && height > 0 else { return "UNKNOWN" }
        let stride = CVPixelBufferGetBytesPerRowOfPlane(buffer,0)
        let bytes = base.assumingMemoryBound(to: UInt8.self)
        var samples = [UInt8](repeating: 0,count: gridW*gridH)
        for y in 0..<gridH { for x in 0..<gridW {
            samples[y*gridW+x] = bytes[min(height-1,y*height/gridH)*stride+min(width-1,x*width/gridW)]
        }}
        return lumaQuality(samples,width: gridW,height: gridH)
    }

    private func unavailable(width: Int, height: Int) -> ObstacleDetectionResult {
        var result = ObstacleDetectionResult(x: 0,y: 0,bbox: (0,0,0,0),pan: 0,proximity: 0,
            distCM: .nan,modeText: fixedModelBlock ?? "SENSOR_FAULT (Core ML unavailable)",uncertaintyScore: 1,isWall: false,
            sectorDists: ["LEFT":.nan,"CENTER":.nan,"RIGHT":.nan],allObstacles: [],
            isZeroLuxBlind: false,isOverheadHazard: false,isDropOffHazard: false,
            camWidth: width,camHeight: height)
        result.isValid = false
        result.sourceTrusted = false
        result.qualityState = "DEGRADED"
        return result
    }

    // ── Disparity Inference ───────────────────────────────────────────────────
    private func inferDisparity(pixelBuffer: CVPixelBuffer) -> [Float]? {
        if let vn = self.vnModel {
            var extractedGrid: [Float]?
            let request = VNCoreMLRequest(model: vn) { [weak self] req, err in
                if let results = req.results as? [VNCoreMLFeatureValueObservation],
                   let multiArray = results.first?.featureValue.multiArrayValue {
                    extractedGrid = self?.extractDisparityGrid(from: multiArray)
                }
            }
            request.imageCropAndScaleOption = .scaleFill
            let handler = VNImageRequestHandler(cvPixelBuffer: pixelBuffer, orientation: .up, options: [:])
            do {
                try handler.perform([request])
                if let grid = extractedGrid {
                    return grid
                }
            } catch {
                print("[HorusEyes] Vision inference error: \(error)")
            }
        }

        // Texture/Sobel output has no verified metric-depth basis.
        return nil
    }

    private func extractDisparityGrid(from multiArray: MLMultiArray) -> [Float]? {
        let shape = multiArray.shape.map { $0.intValue }
        guard shape.count >= 2 else { return nil }
        let mW = shape[shape.count - 1]
        let mH = shape[shape.count - 2]
        let strides = multiArray.strides.map { $0.intValue }
        guard mW > 0, mH > 0, mW <= multiArray.count / mH,
              strides.last == 1, strides[strides.count-2] == mW,
              [.float16,.float32,.double].contains(multiArray.dataType) else { return nil }

        var disparity = [Float](repeating: 200.0, count: gridW * gridH)

        if multiArray.dataType == .float16 {
            let ptr = multiArray.dataPointer.bindMemory(to: Float16.self, capacity: multiArray.count)
            for gy in 0..<gridH {
                let my = min(mH - 1, max(0, (gy * mH) / gridH))
                let rowOffset = my * mW
                for gx in 0..<gridW {
                    let mx = min(mW - 1, max(0, (gx * mW) / gridW))
                    disparity[gy * gridW + gx] = Float(ptr[rowOffset + mx])
                }
            }
        } else if multiArray.dataType == .double {
            let ptr = multiArray.dataPointer.bindMemory(to: Double.self, capacity: multiArray.count)
            for gy in 0..<gridH {
                let my = min(mH - 1, max(0, (gy * mH) / gridH))
                let rowOffset = my * mW
                for gx in 0..<gridW {
                    let mx = min(mW - 1, max(0, (gx * mW) / gridW))
                    disparity[gy * gridW + gx] = Float(ptr[rowOffset + mx])
                }
            }
        } else {
            let ptr = multiArray.dataPointer.bindMemory(to: Float.self, capacity: multiArray.count)
            for gy in 0..<gridH {
                let my = min(mH - 1, max(0, (gy * mH) / gridH))
                let rowOffset = my * mW
                for gx in 0..<gridW {
                    let mx = min(mW - 1, max(0, (gx * mW) / gridW))
                    disparity[gy * gridW + gx] = ptr[rowOffset + mx]
                }
            }
        }
        return disparity
    }

    private func computeNativeSpatialDisparityFallback(pixelBuffer: CVPixelBuffer) -> [Float] {
        CVPixelBufferLockBaseAddress(pixelBuffer, .readOnly)
        defer { CVPixelBufferUnlockBaseAddress(pixelBuffer, .readOnly) }

        guard let yPlane = CVPixelBufferGetBaseAddressOfPlane(pixelBuffer, 0) else {
            return [Float](repeating: 200.0, count: gridW * gridH)
        }

        let origW = CVPixelBufferGetWidthOfPlane(pixelBuffer, 0)
        let origH = CVPixelBufferGetHeightOfPlane(pixelBuffer, 0)
        let bytesPerRow = CVPixelBufferGetBytesPerRowOfPlane(pixelBuffer, 0)
        let ptr = yPlane.assumingMemoryBound(to: UInt8.self)

        var disparity = [Float](repeating: 200.0, count: gridW * gridH)

        let stepX = max(1, origW / gridW)
        let stepY = max(1, origH / gridH)

        // Compute local horizontal and vertical gradient (Sobel-like difference)
        for gy in 1..<(gridH - 1) {
            let py = gy * stepY
            let rowOffset = py * bytesPerRow
            let rowAbove = (py - stepY) * bytesPerRow
            let rowBelow = (py + stepY) * bytesPerRow

            for gx in 1..<(gridW - 1) {
                let px = gx * stepX
                let left = Float(ptr[rowOffset + px - stepX])
                let right = Float(ptr[rowOffset + px + stepX])
                let up = Float(ptr[rowAbove + px])
                let down = Float(ptr[rowBelow + px])
                let center = Float(ptr[rowOffset + px])

                let gradH = abs(right - left)
                let gradV = abs(down - up)
                let edgeMag = gradH + gradV

                // Perspective ground slope & center corridor weighting
                let normY = Float(gy) / Float(gridH)
                let normX = (Float(gx) / Float(gridW)) - 0.5
                let groundBase = normY * 180.0
                let corridorBonus = max(0.0, 1.0 - abs(normX) * 2.0) * 40.0

                // Edge and contrast response simulates object proximity
                let rawVal = 160.0 + groundBase + (edgeMag * 4.5) + (center * 0.4) + corridorBonus
                disparity[gy * gridW + gx] = max(135.0, min(1200.0, rawVal))
            }
        }

        return disparity
    }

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
    private func evaluateSpatialEngineV8(
        rawDisparity: [Float],
        w: Int,
        h: Int,
        meanLuma: Float
    ) -> ObstacleDetectionResult {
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
            let satDist = 13.0 as Float
            let satBbox = (x: w / 4, y: h / 4, w: w / 2, h: h / 2)
            let satObs = SingleObstacle(
                id: 1, x: w / 2, y: h / 2, bbox: satBbox, pan: 0.0,
                proximity: 1.0, distCM: satDist, modeText: "CRITICAL_SATURATED",
                uncertaintyScore: 0.05, isWall: false
            )
            return ObstacleDetectionResult(
                x: w / 2, y: h / 2, bbox: satBbox, pan: 0.0, proximity: 1.0,
                distCM: satDist, modeText: "CRITICAL_SATURATED",
                uncertaintyScore: 0.05, isWall: false,
                sectorDists: ["LEFT": 13.0, "CENTER": 13.0, "RIGHT": 13.0],
                allObstacles: [satObs],
                isZeroLuxBlind: false,
                isOverheadHazard: false,
                isDropOffHazard: false,
                camWidth: w,
                camHeight: h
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
                uncertaintyScore: 0.12,
                isWall: false
            ))
        }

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
