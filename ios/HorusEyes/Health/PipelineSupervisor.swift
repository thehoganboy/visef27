import Foundation
import Combine
import UIKit
import CoreVideo

struct PipelinePresentation {
    let health: HealthSnapshot
    let observation: ObstacleDetectionResult?
}

final class PipelineSupervisor: ObservableObject {
    let physical = PhysicalCaptureController()
    let health = SystemHealth()
    @Published var presentation: PipelinePresentation?
    private let watchQueue = DispatchQueue(label: "HorusEyes.HealthWatch")
    private let inferenceQueue = DispatchQueue(label: "HorusEyes.InferenceOwner")
    private var timer: DispatchSourceTimer?
    private var latest: (UInt64,ObstacleDetectionResult)?
    private var generation: UInt64?
    private var kinematics = KinematicsEngine()
    private var budget = AuditoryBudgetManager()
    private var nextCameraRetry = -Double.infinity
    private var nextHaptic = -Double.infinity
    private var started = false
    private var lifecycleActive = true
    private var userPaused = false
    private weak var researchIMU: IMUManager?

    // Main-thread lifecycle entry point. Model work and native audio I/O have separate owners.
    func start(camera: CameraTorchManager, depth: DepthEngine, audio: SpatialAudioEngine, imu: IMUManager) {
        guard !started else { return }
        started = true
        researchIMU=imu
        camera.setInertialObserver(enabled:imu.researchEnabled) { [weak imu,weak self,weak camera] buffer,key,source,host,arrival,intrinsics in
            imu?.frame(buffer,key:key,source:source,host:host,arrival:arrival,intrinsics:intrinsics)
            if let self=self,let imu=imu,let camera=camera,self.physical.enabled {
                self.physical.frame(buffer,key:key,source:source,host:host,arrival:arrival,intrinsics:intrinsics,
                    camera:camera.physicalMetadata(),imu:imu,depth:depth,owner:self.inferenceQueue)
            }
        }
        lifecycleActive = true
        health.setPaused(userPaused || physical.enabled)
        camera.onFrameProcessed = { [weak self] pixelBuffer,key,settle,luma,at,measurementPTS in
            if self?.physical.enabled == true {return}
            guard let self = self,
                  self.health.cameraFrame(key,at,visible: luma >= 6 && luma <= 250),
                  let ticket = self.health.begin(key,at) else { return }
            DispatchQueue.main.async {
                let blind = camera.isZeroLuxBlind
                self.inferenceQueue.async {
                    defer { self.health.discard(ticket) }
                    guard self.health.canComplete(ticket) else { return }
                    var observation = depth.processFrame(pixelBuffer: pixelBuffer,frameId: key,
                        aeSettleFramesRemaining: settle,meanLuma: luma,isZeroLuxBlind: blind)
                    guard self.health.canComplete(ticket) else { return }
                    if let error = inferenceHealthError(observation) {
                        self.health.finish(ticket,error: error)
                        return
                    }
                    if self.generation != ticket.generation {
                        self.kinematics = KinematicsEngine()
                        self.budget = AuditoryBudgetManager()
                        self.generation = ticket.generation
                    }
                    let motion = self.kinematics.compute(obstacleResult: observation,frameId: key,
                        timestamp: at,aeSettleRemaining: settle,measurementTimestamp: measurementPTS,
                        measurementTimestampBasis:"CMSAMPLEBUFFER_PRESENTATION_TIME")
                    observation.allObstacles = motion.trackedObstacles
                    let decision = self.budget.coordinate(obstacleResult: observation,kinematicsResult: motion)
                    let result = observation
                    // Acceptance synchronously publishes to audio under the health lock.
                    if self.health.finish(ticket,decision) {
                        self.watchQueue.async { self.latest = (key,result) }
                    } else { self.generation = nil }
                }
            }
        }
        camera.onTorchToggled = { on in audio.playEarcon(type: on ? "FLASH_ON" : "FLASH_OFF") }
        if !physical.enabled {audio.start(health: health)}
        camera.start()
        if !userPaused && lifecycleActive { imu.startMotionTracking() } else { imu.stopMotionTracking() }
        let timer = DispatchSource.makeTimerSource(queue: watchQueue)
        self.timer = timer
        timer.schedule(deadline: .now(),repeating: Config.healthCheck)
        timer.setEventHandler { [weak self] in
            guard let self = self else { return }
            let state = self.health.refreshAudio()
            let observation = self.latest.flatMap { state.frameKey == $0.0 ? $0.1 : nil }
            let now = self.health.clock()
            if state.phase != .PAUSED && state.reasons.contains("CAMERA") && now >= self.nextCameraRetry {
                self.nextCameraRetry = now+Config.healthRetry
                camera.requestRecovery()
            }
            let vibrate = state.phase != .PAUSED && state.audioFailed && now >= self.nextHaptic
            if vibrate { self.nextHaptic = now+Config.healthRetry }
            DispatchQueue.main.async {
                guard self.started else { return }
                let current = self.health.snapshot()
                self.presentation = PipelinePresentation(health: current,
                    observation: current.frameKey == state.frameKey ? observation : nil)
                if vibrate && self.lifecycleActive {
                    UINotificationFeedbackGenerator().notificationOccurred(.error)
                }
            }
        }
        timer.resume()
    }

    func setUserPaused(_ value: Bool) {
        userPaused = value
        physical.pause(value || !lifecycleActive)
        health.setPaused(value || !lifecycleActive || physical.enabled)
        if value || !lifecycleActive { researchIMU?.stopMotionTracking() } else { researchIMU?.startMotionTracking() }
    }
    func setLifecycleActive(_ value: Bool) {
        lifecycleActive = value
        physical.pause(userPaused || !value)
        health.setPaused(userPaused || !value || physical.enabled)
        if userPaused || !value { researchIMU?.stopMotionTracking() } else { researchIMU?.startMotionTracking() }
    }
    func setMuted(_ value: Bool) { health.setMuted(value) }

    func stop(camera: CameraTorchManager, audio: SpatialAudioEngine, imu: IMUManager) {
        started = false
        physical.pause(true)
        lifecycleActive = false
        health.setPaused(true)
        timer?.cancel()
        timer = nil
        camera.stop()
        camera.setInertialObserver(enabled:false,observer:nil)
        audio.stop()
        imu.stopMotionTracking()
    }
}
