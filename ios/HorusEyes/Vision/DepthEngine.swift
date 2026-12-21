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
    private var physicalInputSize: [Int]?

    // Grid Dimensions for Processing (4:3 Landscape aspect ratio)
    private let gridW = 64
    private let gridH = 48

    init() {
        // Model loading belongs to the inference owner, after the watchdog starts.
    }
    // Research owner only. No fallback, projection or production safety publication.
    func physicalInference(_ pixelBuffer: CVPixelBuffer) -> ([String:Any],[Float]?) {
        if vnModel==nil && fixedModelBlock==nil {setupCoreMLModel()}
        var identity: [String:Any] = ["calibration_status":"UNVERIFIED","backend":"IOS_VISION_COREML",
            "status":"UNAVAILABLE","reason":fixedModelBlock ?? "COREML_NOT_READY"]
        identity["model_input_size"]=physicalInputSize as Any? ?? NSNull()
        if let url=Bundle.main.url(forResource:"DepthModel.metadata",withExtension:"json"),let data=try? Data(contentsOf:url) {
            identity["artifact_metadata_sha256"]=digest(data)
            identity["artifact_metadata"]=(try? JSONSerialization.jsonObject(with:data)) ?? NSNull()
        }
        let start=DispatchTime.now().uptimeNanoseconds
        guard vnModel != nil,let raw=inferDisparity(pixelBuffer:pixelBuffer) else {return (identity,nil)}
        identity["status"]="AVAILABLE";identity["reason"]="VERIFIED_ARTIFACT_RESEARCH_ONLY"
        identity["latency_ms"]=Double(DispatchTime.now().uptimeNanoseconds-start)/1e6
        identity["output_width"]=gridW;identity["output_height"]=gridH
        identity["output_semantics"]="Existing 64x48 extracted disparity grid; not full network tensor"
        return (identity,raw)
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
            self.physicalInputSize=[width,height]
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

    private let postprocessor=DepthPostprocessor(gridW:64,gridH:48)
    private func evaluateSpatialEngineV8(rawDisparity: [Float],w: Int,h: Int,meanLuma: Float) -> ObstacleDetectionResult {
        postprocessor.evaluate(rawDisparity:rawDisparity,w:w,h:h,meanLuma:meanLuma)
    }
}
