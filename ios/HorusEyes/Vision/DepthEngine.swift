import Foundation
import Combine
import CoreML
import Vision
import CoreVideo
import QuartzCore

final class DepthEngine: ObservableObject {
    @Published var lastResult: ObstacleDetectionResult?
    @Published var inferenceLatencyMs: Float = 0.0

    private var mlModel: MLModel?
    private var vnModel: VNCoreMLModel?
    private let spatial = MiDaSSpatialAnalysis()

    // Grid Dimensions for Processing (4:3 Landscape aspect ratio)
    private var gridW: Int { spatial.gridW }
    private var gridH: Int { spatial.gridH }

    init() {
        setupCoreMLModel()
    }

    // ── Setup Core ML (computeUnits = .all for 16-core Apple Neural Engine) ────
    private func setupCoreMLModel() {
        let configuration = MLModelConfiguration()
        configuration.computeUnits = .all
        configuration.allowLowPrecisionAccumulationOnGPU = true

        // Look for compiled .mlmodelc or .mlpackage in main bundle
        if let modelUrl = Bundle.main.url(forResource: "DepthModel", withExtension: "mlmodelc") {
            loadModel(at: modelUrl, configuration: configuration)
        } else if let pkgUrl = Bundle.main.url(forResource: "DepthModel", withExtension: "mlpackage") {
            do {
                let compiledUrl = try MLModel.compileModel(at: pkgUrl)
                loadModel(at: compiledUrl, configuration: configuration)
            } catch { print("[HorusEyes] Model compile failed: \(error)") }
        } else {
            print("[HorusEyes] DepthModel absent; perception unavailable.")
        }
    }

    private func loadModel(at url: URL, configuration: MLModelConfiguration) {
        do {
            let model = try MLModel(contentsOf: url, configuration: configuration)
            self.mlModel = model
            self.vnModel = try VNCoreMLModel(for: model)
            print("[HorusEyes] Core ML DepthModel loaded; computeUnits all (actual device placement unverified).")
        } catch {
            print("[HorusEyes] Failed to load Core ML model: \(error)")
        }
    }

    // ── Primary Pipeline Execution ────────────────────────────────────────────
    func processFrame(
        pixelBuffer: CVPixelBuffer,
        frameId: UInt64,
        sourceTimestamp: Double = CACurrentMediaTime(),
        aeSettleFramesRemaining: Int,
        meanLuma: Float,
        isZeroLuxBlind: Bool,
        onDepth: ((DepthFrame) -> Void)? = nil
    ) -> ObstacleDetectionResult {
        let startTime = CACurrentMediaTime()
        let width = CVPixelBufferGetWidth(pixelBuffer)
        let height = CVPixelBufferGetHeight(pixelBuffer)

        let geometry = DepthGeometry(width: width, height: height,
            fx: Float(width) / 2 / tan(65 * .pi / 360), cx: Float(width) / 2)
        var frame = DepthFrame(source: .midas, timestamp: sourceTimestamp, geometry: geometry,
            width: 0, height: 0, centimeters: [], confidence: [], detail: "MiDaS calibrated estimate",
            error: "Model output unavailable")
        defer { onDepth?(frame) }

        // Step 0: Immediate Zero-Lux Blind check (Sensor Fault Mode: absolute darkness / camera covered)
        if isZeroLuxBlind || meanLuma < Config.luxZeroBlindThreshold || meanLuma > 250 {
            let blindResult = ObstacleDetectionResult(
                x: width / 2, y: height / 2,
                bbox: (x: width / 4, y: height / 4, w: width / 2, h: height / 2),
                pan: 0.0, proximity: 0.4, distCM: .nan,
                modeText: "SENSOR_BLIND (0-Lux)",
                uncertaintyScore: 0.95, isWall: false,
                sectorDists: ["LEFT": 0.0, "CENTER": 0.0, "RIGHT": 0.0],
                allObstacles: [],
                isZeroLuxBlind: true,
                isOverheadHazard: false,
                isDropOffHazard: false,
                camWidth: width,
                camHeight: height, isValid: false,
                timestamp: sourceTimestamp
            )
            DispatchQueue.main.async { self.lastResult = blindResult }
            return blindResult
        }

        // Generate disparity map (via CoreML ANE Vision or Native Spatial Fallback)
        guard let rawDisparity = inferDisparity(pixelBuffer: pixelBuffer),
              rawDisparity.count == gridW * gridH else {
            return ObstacleDetectionResult(x: 0, y: 0, bbox: (0,0,0,0), pan: 0,
                proximity: 0.4, distCM: .nan, modeText: "MODEL_UNAVAILABLE", uncertaintyScore: 1,
                isWall: false, sectorDists: [:], allObstacles: [], isZeroLuxBlind: false,
                isOverheadHazard: false, isDropOffHazard: false, camWidth: width, camHeight: height,
                isValid: false, timestamp: sourceTimestamp)
        }

        // Stage 1 — Model Integrity Check (Hard-reject completely invalid or catastrophic output)
        var finitePositiveCount = 0
        for val in rawDisparity {
            if val.isFinite && val > 0 {
                finitePositiveCount += 1
            }
        }
        let validSampleRatio = Float(finitePositiveCount) / Float(rawDisparity.count)
        if validSampleRatio < 0.20 {
            // Catastrophic failure or completely nonfinite tensor
            return ObstacleDetectionResult(x: 0, y: 0, bbox: (0,0,0,0), pan: 0,
                proximity: 0.4, distCM: .nan, modeText: "MODEL_OUTPUT_INVALID", uncertaintyScore: 1,
                isWall: false, sectorDists: [:], allObstacles: [], isZeroLuxBlind: false,
                isOverheadHazard: false, isDropOffHazard: false, camWidth: width, camHeight: height,
                isValid: false, timestamp: sourceTimestamp)
        }

        if onDepth != nil {
            frame = DepthFrame(source: .midas, timestamp: sourceTimestamp, geometry: geometry,
                width: gridW, height: gridH,
                centimeters: spatial.metricDepth(rawDisparity),
                confidence: [], detail: "MiDaS calibrated estimate")
        }

        // Stage 2 — Local Observation Validity & Spatial Engine v8
        let result = spatial.evaluateSpatialEngineV8(
            rawDisparity: rawDisparity,
            w: width,
            h: height,
            meanLuma: meanLuma,
            sourceTimestamp: sourceTimestamp
        )

        let elapsedMs = Float((CACurrentMediaTime() - startTime) * 1000.0)
        DispatchQueue.main.async {
            self.inferenceLatencyMs = elapsedMs
            self.lastResult = result
        }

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

        return nil
    }

    private func extractDisparityGrid(from array: MLMultiArray) -> [Float]? {
        let shape = array.shape.map { $0.intValue }
        guard shape == [1, 256, 192] else { return nil }
        // MLMultiArray indexing respects strides and data type, unlike pointer
        // assumptions about a contiguous Float32 buffer.
        var grid = [Float](repeating: 0, count: gridW * gridH)
        for y in 0..<gridH {
            for x in 0..<gridW {
                grid[y * gridW + x] = array[[0, NSNumber(value: y * 256 / gridH),
                    NSNumber(value: x * 192 / gridW)]].floatValue
            }
        }
        return grid
    }

    // ── Non-Linear Proximity Mapping (100% Parity with Python dist_to_proximity) ──
}
