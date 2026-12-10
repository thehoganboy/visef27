import SwiftUI
import AVFoundation
import QuartzCore
import CoreImage

final class AdaptiveDepthManager: ObservableObject {
    let camera = CameraTorchManager()
    private var policy = DepthSourcePolicy()
    @Published private(set) var researchEnabled = false
    @Published private(set) var manualSource: DepthMode?
    @Published private(set) var deviceState = CaptureDeviceState()
    private var thermalHold = false
    private var lastDevicePoll = -Double.infinity
    private var devicePollPending = false
    private var evidenceStart = 0.0

    private var hot: Bool {
        [.serious, .critical].contains(ProcessInfo.processInfo.thermalState)
    }

    private func configurePolicy() {
        policy.configure(lidar: LiDARCapture.supported, calibratedStereo: StereoCapture.hasCalibratedPair)
    }

    private var competitionMiDaS: Bool {
        !UserDefaults.standard.bool(forKey: "VAMPIORAdaptiveSources")
    }

    func useAutomaticSelection() {
        manualSource = nil
        stereoCaptureOnly = false
        stereoStrategy = .automatic
        configurePolicy()
        switchSource(competitionMiDaS ? .midas : policy.preferred(hot: hot), reason: "automatic selection")
    }

    func toggleFlashlight() { pollCamera(toggle: true) }

    private func pollCamera(toggle: Bool = false) {
        guard sourceStarted, !stopping, !thermalHold, toggle || !devicePollPending else { return }
        let token = captureEpoch
        devicePollPending = true
        let apply: (CaptureDeviceState) -> Void = { [weak self] state in
            guard let self, self.captureEpoch == token else { return }
            self.devicePollPending = false
            if self.deviceState != state { self.deviceState = state }
        }
        if let stereo { stereo.cameraState(toggle: toggle, completion: apply) }
        else if let lidar { apply(lidar.cameraState(toggle: toggle)) }
        else if mode == .midas { camera.cameraState(toggle: toggle, completion: apply) }
        else { devicePollPending = false }
    }

    private let audio = SpatialAudioEngine()
    private let imu = IMUManager()
    @Published private(set) var mode: DepthMode = .midas
    @Published private(set) var preview: CGImage?
    @Published private(set) var diagnostics = ""
    @Published private(set) var exportURL: URL?
    @Published private(set) var stereoPairURL: URL?
    @Published private(set) var stereoHealth = ""
    @Published private(set) var stereoStrategy: StereoDeliveryStrategy = .automatic
    @Published private(set) var stereoCaptureOnly = false
    @Published var showStereoDisparity = false { didSet { updateStereoProcessing() } }
    @Published var showStereoDepth = false { didSet { updateStereoProcessing() } }
    @Published private(set) var stereoDepth: CGImage?
    @Published private(set) var stereoDisparity: CGImage?
    @Published private(set) var stereoPairFailed = false
    private let journal = DepthDiagnostics()
    private let imageContext = CIContext(options: [.cacheIntermediates: false])
    private var epoch = DepthSourceEpoch()
    private var captureEpoch = 0
    private var sourceStarted = false
    private var stopping = false
    private var lidar: LiDARCapture?
    private var stereo: StereoCapture?
    private var sequence: UInt64 = 0
    private var modeReady = false
    private var stereoDiagnosticReady = false
    private var lastStereoPreviewAt: Double = 0
    @Published var active = false
    @Published private(set) var multiObjectTTC = false
    @Published private(set) var lifecycle: PerceptionLifecycle = .paused
    @Published private(set) var readiness: DepthReadiness = .captureReady
    @Published private(set) var risk: PerceptionRisk = .unknown
    @Published private(set) var selectedHazardID: Int?
    @Published private(set) var displayTracks: [MetricObstacleTracker.Track] = []
    @Published private(set) var provisionalROICM: Float?
    @Published private(set) var calibrationQuality: StereoCalibrationQuality?
    private var calibrationPreview = false
    @Published var result: ObstacleDetectionResult?
    @Published var advisory = DirectionalAdvisory()
    private let lock = NSLock()
    private let inferenceQueue = DispatchQueue(label: "com.horuseyes.inference", qos: .userInitiated)
    private var enabled = false
    private var busy = false
    private var ttcRevision = 0
    private var workerTTCRevision = -1
    private var workerGeneration = -1
    private var depth: DepthEngine?
    private var kin = KinematicsEngine()
    private var tracker = MetricObstacleTracker()
    private var distantTracker = MetricObstacleTracker()
    private var coordinator = AdvisoryCoordinator()
    private var cautionCue = CautionCueGate()
    private var currentAudioCue = "MUTED"
    private var lastCaptureTimestamp = 0.0
    private var captureInterval = 0.0
    private var budget = AuditoryBudgetManager()
    private var termination = WarningTermination()
    private var qualityGate = ObservationQualityGate()
    private var timer: Timer?
    private var started: Double = 0
    private var yaw: Float = 0
    private var prevAngle: Double? = nil
    private var isAppeared: Bool = false
    private var lastAcceptedFrameId: UInt64 = 0
    private var lastAcceptedTimestamp: Double = 0.0
    func appear() {
        guard !isAppeared else { return }
        isAppeared = true
        if let reason = StereoCapture.unsupportedReason {
            journal.recordStereo(.init(stage: "capability", error: reason))
        }

        researchEnabled = UserDefaults.standard.bool(forKey: "VAMPIORResearch")
        if !researchEnabled {
            manualSource = nil
            showStereoDepth = false
            showStereoDisparity = false
            stereoStrategy = .automatic
            stereoCaptureOnly = false
        }
        configurePolicy()
        mode = manualSource ?? (competitionMiDaS ? .midas : policy.preferred(hot: hot))
        thermalHold = ProcessInfo.processInfo.thermalState == .critical
        journal.switchRequested(mode, reason: manualSource == nil ? "automatic startup" : "research override")
        reconcileCapture()
        imu.startMotionTracking()
        timer?.invalidate()
        timer = Timer.scheduledTimer(withTimeInterval: 0.10, repeats: true) { [weak self] _ in self?.tick() }
    }

    static func unsupported(_ mode: DepthMode) -> String? {
        switch mode {
        case .midas: return nil
        case .lidar:
            return mode.unavailableReason(hasHardware: LiDARCapture.supported)
        case .stereo:
            return StereoCapture.unsupportedReason
        }
    }

    func select(_ selected: DepthMode) {
        guard researchEnabled, Self.unsupported(selected) == nil else { return }
        manualSource = selected
        switchSource(selected, reason: "research override")
    }

    private func switchSource(_ selected: DepthMode, reason: String) {
        mode = selected
        resetEvidence(active)
        journal.switchRequested(selected, reason: reason)
        exportURL = nil
        stereoPairURL = nil
        stereoDisparity = nil
        stereoDepth = nil
        stereoHealth = ""
        stereoPairFailed = false
        lastStereoPreviewAt = 0
        calibrationQuality = nil
        diagnostics = selected == .stereo ? "CAPTURE INITIALIZING" : ""
        preview = nil
        restartCapture()
    }

    private func restartCapture() {
        guard !stopping else { return }
        lock.lock()
        captureEpoch += 1
        lock.unlock()
        deviceState = CaptureDeviceState()
        devicePollPending = false
        sourceStarted = false
        stopping = true
        let complete = { [weak self] in
            guard let self else { return }
            self.stopping = false
            self.reconcileCapture()
        }
        if let stereo {
            self.stereo = nil
            stereo.stop(completion: complete)
        } else {
            lidar?.stop()
            lidar = nil
            camera.setGuidanceActive(false)
            camera.stop(completion: complete)
        }
    }

    private func reconcileCapture() {
        guard isAppeared, !thermalHold, !stopping, !sourceStarted else { return }
        policy.begin(at: CACurrentMediaTime())
        sourceStarted = true
        let captureToken = captureEpoch
        let selected = mode
        if selected == .midas {
            camera.setFrameHandler { [weak self] buffer, _, settle, luma, capturedAt in
                self?.submit(captureToken: captureToken, timestamp: capturedAt, settle: settle, rgb: buffer) { _ in
                    if self?.depth == nil { self?.depth = DepthEngine() }
                    var frame: DepthFrame?
                    let obs = self?.depth?.processFrame(pixelBuffer: buffer, frameId: 0, sourceTimestamp: capturedAt,
                        aeSettleFramesRemaining: settle, meanLuma: luma,
                        isZeroLuxBlind: luma < Config.luxZeroBlindThreshold, onDepth: { frame = $0 })
                    return (obs, frame, nil)
                }
            }
            camera.setGuidanceActive(active)
            camera.start { [weak self] reason in
                guard let self, self.captureEpoch == captureToken else { return }
                self.sourceFailed(reason)
            }
            return
        }

        let startNative = { [weak self] in
            guard let self, self.isAppeared, self.captureEpoch == captureToken else { return }
            guard AVCaptureDevice.authorizationStatus(for: .video) == .authorized else {
                if selected == .stereo { self.journal.recordStereo(.init(stage: "permission", error: "Camera access denied")) }
                self.sourceFailed("Camera access denied")
                return
            }
            let receive: (DepthFrame, CVPixelBuffer?) -> Void = { [weak self] frame, buffer in
                guard let self else { return }
                self.submit(captureToken: captureToken, timestamp: frame.timestamp, settle: 0, previewWhilePaused: true, rgb: buffer) { evaluate in
                    let portrait = buffer.map { CIImage(cvPixelBuffer: $0).oriented(.right) }
                    let image = portrait.flatMap { self.imageContext.createCGImage($0, from: $0.extent) }
                    let observation = evaluate && frame.error == nil ? frame.spatialObservation() : nil
                    return (observation, frame, image)
                }
            }
            let fail: (String) -> Void = { [weak self] reason in
                DispatchQueue.main.async {
                    guard let self, self.captureEpoch == captureToken else { return }
                    if self.diagnostics != reason {
                        self.sourceFailed(reason)
                        self.preview = nil
                        self.stereoDisparity = nil
                        self.stereoDepth = nil
                    }
                }
            }
            if selected == .lidar {
                let source = LiDARCapture(onFrame: receive, onError: fail)
                self.lidar = source
                source.start()
            } else {
                let source = StereoCapture(onFrame: receive, onError: fail,
                    strategy: self.stereoStrategy, captureOnly: self.stereoCaptureOnly, requiresProfile: self.manualSource == nil,
                    depthRequested: self.wantsStereoDepth, calibrationPreview: self.calibrationPreview,
                    motionRate: { [weak self] in self?.currentYaw() ?? 0 },
                    onReset: { [weak self] in
                        DispatchQueue.main.async {
                            guard let self, self.captureEpoch == captureToken else { return }
                            self.resetEvidence(self.active)
                            self.preview = nil
                            self.stereoDisparity = nil
                            self.stereoDepth = nil
                            self.stereoPairURL = nil
                            self.stereoHealth = ""
                        }
                    }) { [weak self] event in
                    DispatchQueue.main.async {
                        guard let self else { return }
                        self.journal.recordStereo(event)
                        guard self.captureEpoch == captureToken else { return }
                        if !event.message.isEmpty { self.diagnostics = event.message }
                        self.stereoHealth = Self.stereoSummary(event)
                    }
                }
                self.stereo = source
                source.start()
            }
        }
        if AVCaptureDevice.authorizationStatus(for: .video) == .notDetermined {
            AVCaptureDevice.requestAccess(for: .video) { _ in DispatchQueue.main.async(execute: startNative) }
        } else {
            startNative()
        }
    }

    private var wantsStereoDepth: Bool { active || showStereoDepth || showStereoDisparity }

    private func updateStereoProcessing() {
        stereo?.setDepthRequested(wantsStereoDepth)
    }

    private func currentYaw() -> Float {
        lock.lock()
        defer { lock.unlock() }
        return yaw
    }

    private func submit(captureToken: Int, timestamp capturedAt: Double, settle: Int, previewWhilePaused: Bool = false,
                        rgb: CVPixelBuffer? = nil,
                        work: @escaping (Bool) -> (ObstacleDetectionResult?, DepthFrame?, CGImage?)) {
        lock.lock()
        guard captureEpoch == captureToken, capturedAt >= evidenceStart, (enabled || previewWhilePaused) else {
            lock.unlock()
            return
        }
        if capturedAt.isFinite, capturedAt > lastCaptureTimestamp {
            let dt = capturedAt - lastCaptureTimestamp
            captureInterval = (0.002...0.5).contains(dt)
                ? (captureInterval == 0 ? dt : captureInterval * 0.9 + dt * 0.1) : 0
            lastCaptureTimestamp = capturedAt
        }
        guard !busy else {
            lock.unlock()
            return
        }
        busy = true
        let token = epoch.value
        let rate = yaw
        sequence += 1
        let frameId = sequence
        let evaluate = enabled
        let multi = multiObjectTTC
        let revision = ttcRevision
        let captureFPS: Double? = captureInterval > 0 ? 1 / captureInterval : nil
        lock.unlock()

        inferenceQueue.async {
            let began = CACurrentMediaTime()
            let (observation, frame, image) = work(evaluate)
            let quality = evaluate ? rgb.flatMap(Self.measureRGB) : nil
            var obs = observation
            var display: [MetricObstacleTracker.Track] = []
            var kinematics: KinematicsResult?
            if evaluate {
                if self.workerGeneration != token {
                    self.kin = KinematicsEngine()
                    self.tracker = MetricObstacleTracker()
                    self.distantTracker = MetricObstacleTracker()
                    self.workerGeneration = token
                }
                if self.workerTTCRevision != revision {
                    self.kin.resetMultiHistory()
                    self.distantTracker = MetricObstacleTracker()
                    self.workerTTCRevision = revision
                }
                if obs == nil { self.kin.resetMultiHistory() }
                if var measured = obs {
                    var farDisplay: [MetricObstacleTracker.Track] = []
                    if measured.isValid {
                        let update = self.tracker.update(measured.allObstacles, timestamp: capturedAt,
                            imageSize: CGSize(width: measured.camWidth, height: measured.camHeight), yawRate: rate)
                        measured.allObstacles = update.observations
                        measured.primaryTrackID = update.observations.first {
                            $0.x == measured.x && $0.y == measured.y && $0.distCM == measured.distCM
                        }?.id
                        display = update.display
                        if multi, let frame, frame.source == .midas {
                            let far = distantMotionCandidates(frame: frame, observation: measured)
                            let motion = self.distantTracker.update(far, timestamp: capturedAt,
                                imageSize: CGSize(width: measured.camWidth, height: measured.camHeight), yawRate: rate)
                            // Tách namespace ID để nhánh xa không ảnh hưởng tracking gần.
                            measured.motionCandidates = motion.observations.filter { $0.id > 0 }.map { object in
                                var copy = object
                                copy.id += 1_000_000
                                return copy
                            }
                            farDisplay = motion.display.map { track in
                                MetricObstacleTracker.Track(id: track.id + 1_000_000, box: track.box,
                                    distanceCM: track.distanceCM, confidence: track.confidence,
                                    isWall: track.isWall, isCritical: track.isCritical)
                            }
                        }
                    }
                    obs = measured
                    kinematics = self.kin.compute(obstacleResult: measured, frameId: frameId, timestamp: capturedAt,
                        aeSettleRemaining: settle, imuYawRateRadS: rate, multiObject: multi)
                    if let kinematics {
                        let visible = Set(kinematics.candidates(in: measured).map(\.id))
                        display += farDisplay.filter { visible.contains($0.id) }
                        if multi {
                            let urgent = Set(kinematics.candidates(in: measured).filter {
                                kinematics.ttc(for: $0, in: measured) <= Config.ttcCritical
                            }.map(\.id))
                            for i in display.indices where urgent.contains(display[i].id) {
                                let track = display[i]
                                display[i] = MetricObstacleTracker.Track(id: track.id, box: track.box,
                                    distanceCM: track.distanceCM, confidence: track.confidence,
                                    isWall: track.isWall, isCritical: true)
                            }
                        }
                    }
                }
            }
            let inferenceMS = (CACurrentMediaTime() - began) * 1000 + (frame?.captureProcessingMS ?? 0)
            let acceptedObservation = obs
            let acceptedTracks = display
            let acceptedRisk = kinematics
            DispatchQueue.main.async {
                // Chỉ giữ một khung hình chờ cập nhật giao diện, kể cả khi luồng chính đang bận.
                defer {
                    self.lock.lock()
                    self.busy = false
                    self.lock.unlock()
                }
                let now = CACurrentMediaTime()
                guard self.captureEpoch == captureToken, self.epoch.value == token, self.ttcRevision == revision,
                      frameId > self.lastAcceptedFrameId else { return }
                guard self.epoch.accepts(token, timestamp: capturedAt, now: now, after: self.lastAcceptedTimestamp) else {
                    if self.researchEnabled, let frame, now - capturedAt > 0.75 {
                        self.journal.record(frame: frame, observation: nil, state: "UNAVAILABLE",
                            reason: "SOURCE_FRAME_STALE", inferenceMS: inferenceMS, endToEndMS: (now - capturedAt) * 1000)
                    }
                    return
                }
                self.lastAcceptedFrameId = frameId
                self.lastAcceptedTimestamp = capturedAt
                if let image { self.preview = image }
                if let frame {
                    self.updateDiagnostics(frame, observation: acceptedObservation, latencyMS: inferenceMS)
                }
                guard evaluate else { return }
                let measured = acceptedObservation
                let hazard = measured?.isValid == true && (measured?.allObstacles.isEmpty == false ||
                    measured?.isOverheadHazard == true || measured?.isDropOffHazard == true)
                let bins = measured?.spatialBins ?? []
                let usable = measured?.isValid == true && !bins.isEmpty &&
                    (bins.filter { $0.isValid }.count * 4 >= bins.count || localForwardSupport(bins))
                let qualityValid = self.qualityGate.permits(source: self.mode, rgb: quality, age: now - capturedAt,
                    yawRate: rate, wellSupported: usable, settling: settle > 0, stereoSkewMS: frame?.stereoMetrics?.skewMS, at: capturedAt)
                self.policy.observe(at: now, usable: qualityValid, hazard: hazard, latencyMS: inferenceMS)
                self.publishDecision(observation: acceptedObservation, tracks: acceptedTracks, frame: frame,
                    risk: acceptedRisk, yawRate: rate, timestamp: capturedAt, now: now, inferenceMS: inferenceMS,
                    captureFPS: captureFPS, quality: quality, qualityValid: qualityValid)
            }
        }
    }

    private static func measureRGB(_ buffer: CVPixelBuffer) -> ObservationQuality? {
        guard CVPixelBufferLockBaseAddress(buffer, .readOnly) == kCVReturnSuccess else { return nil }
        defer { CVPixelBufferUnlockBaseAddress(buffer, .readOnly) }
        if CVPixelBufferIsPlanar(buffer), let address = CVPixelBufferGetBaseAddressOfPlane(buffer, 0) {
            let base = address.assumingMemoryBound(to: UInt8.self)
            let pitch = CVPixelBufferGetBytesPerRowOfPlane(buffer, 0)
            let format = CVPixelBufferGetPixelFormatType(buffer)
            let videoRange = format == kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange
            return ObservationQuality.measure(width: CVPixelBufferGetWidthOfPlane(buffer, 0),
                height: CVPixelBufferGetHeightOfPlane(buffer, 0)) { x, y in
                let sample = Double(base[y * pitch + x])
                return videoRange ? min(255, max(0, (sample - 16) * 255 / 219)) : sample
            }
        }
        guard CVPixelBufferGetPixelFormatType(buffer) == kCVPixelFormatType_32BGRA,
              let address = CVPixelBufferGetBaseAddress(buffer) else { return nil }
        let base = address.assumingMemoryBound(to: UInt8.self)
        let pitch = CVPixelBufferGetBytesPerRow(buffer)
        return ObservationQuality.measure(width: CVPixelBufferGetWidth(buffer),
            height: CVPixelBufferGetHeight(buffer)) { x, y in
            let i = y * pitch + 4 * x
            return 0.0722 * Double(base[i]) + 0.7152 * Double(base[i + 1]) + 0.2126 * Double(base[i + 2])
        }
    }

    private func updateDiagnostics(_ frame: DepthFrame, observation: ObstacleDetectionResult?, latencyMS: Double) {
        if researchEnabled, frame.source == .stereo {
            lastStereoPreviewAt = frame.timestamp
            stereoDisparity = frame.stereoDisparity.flatMap(Self.disparityImage)
            stereoDepth = frame.stereoDepthPreview.flatMap(Self.disparityImage)
            provisionalROICM = frame.provisionalROICM
            if calibrationPreview { calibrationQuality = frame.calibrationQuality }
            if !stereoDiagnosticReady {
                stereoDiagnosticReady = true
                journal.switchOutcome(frame.source, outcome: "capture_ready", completing: false)
            }
        }
        readiness = frame.readiness
        if researchEnabled { diagnostics = journal.label(frame: frame, observation: observation, latencyMS: latencyMS) }
        if observation?.isValid == true, !modeReady {
            modeReady = true
            journal.switchOutcome(frame.source, outcome: "depth_ready")
        }
    }

    private func publishDecision(observation: ObstacleDetectionResult?, tracks: [MetricObstacleTracker.Track],
                                 frame: DepthFrame?, risk kinematics: KinematicsResult?, yawRate: Float,
                                 timestamp: Double, now: Double, inferenceMS: Double, captureFPS: Double?,
                                 quality: ObservationQuality?, qualityValid: Bool) {
        var terminationDecision: WarningTermination.Decision?
        var selected: BudgetDecision?
        if let observation, observation.isValid, !observation.isZeroLuxBlind, let kinematics {
            lifecycle = .running
            risk = PerceptionRisk(kinematics.threatLevel)
            result = observation
            displayTracks = tracks
            advisory = coordinator.decide(source: mode, observation: observation, risk: kinematics,
                now: now, yawRate: yawRate, previousAngle: prevAngle, corridorAware: true)
            let stop = confirmedStop(observation, kinematics: kinematics, advisory: advisory)
            let event = termination.evaluate(at: timestamp, observation: observation, kinematics: kinematics,
                advisory: advisory, valid: qualityValid, sectors: frame?.fiveSectorP10 ?? [], corridorAware: true)
            terminationDecision = event
            let clearanceHold = !Config.refinedCoverage && event.state == .caution &&
                (advisory.status != .available || event.retainingWarning)
            if (!qualityValid || clearanceHold) && !stop {
                withhold(qualityValid ? event.reason : "OBSERVATION_DEGRADED", at: timestamp, now: now)
                if currentCloseHazard(observation) || (kinematics.perObjectTTC != nil && kinematics.candidates(in: observation).contains {
                    kinematics.ttc(for: $0, in: observation) <= Config.ttcWarning
                }) {
                    clearStatusCue()
                    selected = budget.coordinate(obstacleResult: observation, kinematicsResult: kinematics)
                    if let selected { outputAudio(selected) }
                }
            } else {
                prevAngle = advisory.status == .available ? advisory.angleDeg : nil
                var decision = budget.coordinate(obstacleResult: observation, kinematicsResult: kinematics, advisory: advisory)
                // Chờ xác nhận ngắt âm không đồng nghĩa mất dữ liệu hướng.
                if qualityValid && advisory.status == .available && event.state == .caution && !event.h && !currentCloseHazard(observation) {
                    if event.retainingWarning { risk = .unresolved }
                    decision = silentDecision()
                }
                if decision.hazardID == nil { decision.hazardID = observation.primaryTrackID }
                selected = decision
                if decision.isActive {
                    clearStatusCue()
                    outputAudio(decision)
                } else if advisory.status == .unavailable || (event.state == .caution && event.retainingWarning) {
                    indicateUnavailable(now: now)
                } else {
                    clearStatusCue()
                    outputAudio(decision)
                }
            }
        } else {
            terminationDecision = termination.update(at: timestamp, valid: false, observedIDs: [],
                trackingHazard: false, corridorClear: false)
            if frame?.readiness == .depthReady { readiness = .insufficientEvidence }
            let reason = observation?.isZeroLuxBlind == true ? "SENSOR_BLIND" : frame?.error ?? (mode == .stereo ? "INSUFFICIENT_DEPTH_COVERAGE" : "INSUFFICIENT_EVIDENCE")
            withhold(reason, at: timestamp, now: now, fault: observation?.isZeroLuxBlind == true)
        }
        selectedHazardID = multiObjectTTC && selected?.isActive == true ? selected?.hazardID : nil
        if researchEnabled, let frame {
            journal.record(frame: frame, observation: observation, state: advisory.state,
                reason: advisory.reasonCode, inferenceMS: inferenceMS, endToEndMS: (now - timestamp) * 1000,
                tracks: tracks, angle: advisory.angleDeg, risk: kinematics?.threatLevel ?? "UNKNOWN",
                audioCue: currentAudioCue, captureFPS: frame.source == .stereo ? nil : captureFPS,
                quality: quality, termination: terminationDecision, audio: audio.metrics(), selected: selected, kinematics: kinematics)
        }
    }

    private func tick() {
        lock.lock()
        yaw = imu.yawRateRadS
        lock.unlock()
        let now = CACurrentMediaTime()
        if !thermalHold, ProcessInfo.processInfo.thermalState == .critical {
            thermalHold = true
            journal.recordLifecycle(mode, state: "THERMAL_SUSPEND", timestamp: now)
            resetEvidence(active)
            preview = nil
            restartCapture()
        } else if thermalHold, !hot {
            thermalHold = false
            journal.recordLifecycle(mode, state: "THERMAL_RECOVERY", timestamp: now)
            resetEvidence(active)
            reconcileCapture()
        }
        guard !thermalHold else { return }
        if now - lastDevicePoll >= 0.5 {
            lastDevicePoll = now
            pollCamera()
        }
        if mode == .stereo, now - lastStereoPreviewAt > 0.75 {
            stereoDepth = nil
            stereoDisparity = nil
            provisionalROICM = nil
            calibrationQuality = nil
        }
        guard active, !stopping, sourceStarted else { return }
        if manualSource == nil, !competitionMiDaS, AVCaptureDevice.authorizationStatus(for: .video) == .authorized,
           let next = policy.transition(from: mode, at: now, hot: hot, pressure: deviceState.pressure) {
            switchSource(next, reason: policy.transitionReason)
            return
        }
        let age = now - lastAcceptedTimestamp
        if age > (multiObjectTTC ? KinematicsEngine.trackLifetime : 0.25) {
            result = nil
            displayTracks = []
        }
        if (lastAcceptedTimestamp > 0 && age > 0.75) || (now - started > 1.5 && lastAcceptedTimestamp == 0) {
            if readiness != .stale {
                _ = termination.update(at: now, valid: false, observedIDs: [], trackingHazard: false, corridorClear: false)
            }
            readiness = .stale
            withhold("SOURCE_FRAME_STALE", at: lastAcceptedTimestamp, now: now, fault: true)
        } else if cautionCue.since != nil {
            indicateUnavailable(now: now)
        }
    }

    private func silentDecision() -> BudgetDecision {
        BudgetDecision(isActive: false, pan: 0, proximity: 0, distCM: .nan, ttc: .infinity,
            priorityScore: 0, volumeFactor: 0, safeDirection: "NONE", cueMode: "MUTED", threatLevel: "UNKNOWN", suppressedCount: 0)
    }

    private func indicateUnavailable(now: Double) {
        if cautionCue.update(at: now) {
            outputAudio(BudgetDecision(isActive: true, pan: 0, proximity: 0.4, distCM: .nan,
                ttc: .infinity, priorityScore: 0, volumeFactor: 0.35, safeDirection: "NONE",
                cueMode: "SYSTEM_FAULT_TONE", threatLevel: "SENSOR_FAULT", suppressedCount: 0))
        } else {
            outputAudio(silentDecision())
        }
    }

    private func outputAudio(_ decision: BudgetDecision) {
        currentAudioCue = decision.isActive ? decision.cueMode : "MUTED"
        audio.update(decision: decision)
    }

    private func clearStatusCue() {
        cautionCue.clear()
    }

    private func withhold(_ reason: String, at timestamp: Double, now: Double, fault: Bool = false) {
        lifecycle = fault ? .sensorFault : .running
        risk = .unknown
        result = nil
        displayTracks = []
        prevAngle = nil
        coordinator = AdvisoryCoordinator()
        advisory = DirectionalAdvisory(state: "UNAVAILABLE", sourceTimestamp: timestamp, reasonCode: reason)
        indicateUnavailable(now: now)
    }

    func setMultiObjectTTC(_ value: Bool) {
        guard multiObjectTTC != value else { return }
        lock.lock()
        ttcRevision += 1
        evidenceStart = CACurrentMediaTime()
        multiObjectTTC = value
        lock.unlock()
        displayTracks = []
        if advisory.status == .available {
            advisory = DirectionalAdvisory(state: "UNAVAILABLE", reasonCode: "TTC_MODE_CHANGED")
        }
    }

    func toggle() { setActive(!active) }

    func retryCapture() {
        resetEvidence(active)
        preview = nil
        restartCapture()
    }

    private func sourceFailed(_ reason: String) {
        if manualSource == nil, !competitionMiDaS, AVCaptureDevice.authorizationStatus(for: .video) == .authorized,
           let next = policy.transition(from: mode, at: CACurrentMediaTime(), hot: hot, failed: true) {
            journal.switchOutcome(mode, outcome: reason)
            switchSource(next, reason: reason)
            return
        }
        resetEvidence(active)
        diagnostics = reason
        if active { withhold(reason, at: 0, now: CACurrentMediaTime(), fault: true) }
        journal.switchOutcome(mode, outcome: reason)
    }

    func configureStereo(strategy: StereoDeliveryStrategy, captureOnly: Bool) {
        stereoStrategy = strategy
        stereoCaptureOnly = captureOnly
        select(.stereo)
    }

    private static func stereoSummary(_ event: StereoCapture.Event) -> String {
        let format = [event.formatA, event.formatB].map { $0.split(separator: "/").first.map(String.init) ?? "?" }
        let profile = "\(event.pair) \(format.joined(separator: " / ")) @ \(event.fps) • \(event.strategy)"
        guard let stats = event.telemetry else { return event.stage + " • " + profile }
        let a = stats.cameras[0], b = stats.cameras[1]
        let statusA = a.samples > 0 ? "CAMERA A READY" : "A waiting"
        let statusB = b.samples > 0 ? "CAMERA B READY" : "B waiting"
        let rejected = stats.rejectionFraction * 100
        let skew = [stats.medianSkewMS ?? stats.candidateMedianSkewMS, stats.p95SkewMS ?? stats.candidateP95SkewMS].map { $0.map { String(format: "%.1f", $0) } ?? "–" }
        return profile + "\n" + event.stage + " • " + statusA + " / " + statusB + "\n"
            + String(format: "A %.1f / B %.1f / pair %.1f FPS • reject %.0f%%", a.fps, b.fps, stats.pairFPS, rejected)
            + "\n" + (stats.medianSkewMS == nil ? "Candidate" : "Paired") + " skew median/P95 " + skew.joined(separator: "/") + " ms"
    }

    static func disparityImage(_ disparity: StereoDisparityPreview) -> CGImage? {
        guard let provider = CGDataProvider(data: disparity.pixels as CFData) else { return nil }
        return CGImage(width: disparity.width, height: disparity.height, bitsPerComponent: 8, bitsPerPixel: 8,
            bytesPerRow: disparity.width, space: CGColorSpaceCreateDeviceGray(), bitmapInfo: [],
            provider: provider, decode: nil, shouldInterpolate: false, intent: .defaultIntent)
    }

    func setCalibrationPreview(_ value: Bool) {
        calibrationPreview = value
        calibrationQuality = nil
        stereo?.setCalibrationPreview(value)
    }

    func captureCalibrationPair(_ completion: @escaping (URL?, StereoCalibrationQuality?) -> Void) {
        guard mode == .stereo, let stereo else { completion(nil, nil); return }
        let token = captureEpoch
        stereo.requestPair(calibration: true) { [weak self] url, quality in
            guard self?.captureEpoch == token else {
                if let url { try? FileManager.default.removeItem(at: url) }
                completion(nil, nil)
                return
            }
            completion(url, quality)
        }
    }

    func importStereoCalibration(_ url: URL) throws {
        let access = url.startAccessingSecurityScopedResource()
        defer { if access { url.stopAccessingSecurityScopedResource() } }
        let size = try url.resourceValues(forKeys: [.fileSizeKey]).fileSize ?? 0
        guard size > 0, size <= 256 * 1024 else { throw CalibrationImportError(message: "Invalid profile file size") }
        let data = try Data(contentsOf: url)
        let profile = try JSONDecoder().decode(StereoCalibration.self, from: data)
        let issues = profile.validationIssues()
        guard issues.isEmpty else { throw CalibrationImportError(message: issues.joined(separator: "\n")) }
        try profile.save(data)
        select(.stereo)
    }

    private struct CalibrationImportError: LocalizedError {
        let message: String
        var errorDescription: String? { message }
    }

    func captureStereoPair() {
        guard let stereo else { return }
        stereoPairURL = nil
        stereoPairFailed = false
        let token = captureEpoch
        stereo.requestPair { [weak self] url, _ in
            guard let self, self.captureEpoch == token else { return }
            self.stereoPairURL = url
            self.stereoPairFailed = url == nil
        }
    }

    func prepareExport() {
        do { exportURL = try journal.export() }
        catch { diagnostics = "Export failed: \(error.localizedDescription)" }
    }

    func setActive(_ value: Bool) {
        guard active != value else { return }
        resetEvidence(value)
        policy.begin(at: CACurrentMediaTime())
        if mode == .midas {
            camera.setGuidanceActive(value)
            if !value { camera.forceTorchOff() }
        }
        if value { audio.start() } else { audio.stop() }
        updateStereoProcessing()
        UIImpactFeedbackGenerator(style: .soft).impactOccurred()
    }

    private func resetEvidence(_ value: Bool) {
        lock.lock()
        epoch.invalidate()
        evidenceStart = CACurrentMediaTime()
        enabled = value
        lastCaptureTimestamp = 0
        captureInterval = 0
        lock.unlock()
        active = value
        lifecycle = value ? .initializing : .paused
        readiness = .captureReady
        risk = .unknown
        modeReady = false
        stereoDiagnosticReady = false
        coordinator = AdvisoryCoordinator()
        budget = AuditoryBudgetManager()
        termination = WarningTermination()
        qualityGate = ObservationQualityGate()
        result = nil
        displayTracks = []
        provisionalROICM = nil
        advisory = DirectionalAdvisory()
        prevAngle = nil
        lastAcceptedFrameId = 0
        lastAcceptedTimestamp = 0
        started = CACurrentMediaTime()
        cautionCue = CautionCueGate()
        outputAudio(silentDecision())
        journal.recordLifecycle(mode, state: value ? "INITIALIZING" : "PAUSED", timestamp: started)
    }

    func disappear() {
        guard isAppeared else { return }
        isAppeared = false

        camera.setGuidanceActive(false)
        camera.forceTorchOff()
        setActive(false); timer?.invalidate(); timer = nil
        preview = nil
        stereoDisparity = nil
        stereoHealth = ""
        diagnostics = ""
        restartCapture(); imu.stopMotionTracking(); audio.stop()
    }
}
