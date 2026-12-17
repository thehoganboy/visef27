import Foundation
import Combine
import UIKit
import CoreVideo

struct PipelinePresentation {
    let health: HealthSnapshot
    let observation: ObstacleDetectionResult?
}

final class PipelineSupervisor: ObservableObject {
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
    private weak var audio: SpatialAudioEngine?
    private var started = false
    private var lifecycleActive = true
    private var userPaused = false

    // Main-thread lifecycle entry point. Model work and native audio I/O have separate owners.
    func start(camera: CameraTorchManager, depth: DepthEngine, audio: SpatialAudioEngine, imu: IMUManager) {
        guard !started else { return }
        started = true
        self.audio = audio
        lifecycleActive = true
        health.setPaused(userPaused)
        camera.onFrameProcessed = { [weak self] pixelBuffer,key,settle,luma,at in
            guard let self = self,
                  self.health.cameraFrame(key,at,visible: luma >= 6 && luma <= 250),
                  let ticket = self.health.begin(key,at) else { return }
            DispatchQueue.main.async {
                let speed = imu.estimatedWalkSpeedCmS
                let yaw = imu.yawRateRadS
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
                        timestamp: at,aeSettleRemaining: settle,userWalkSpeedCmS: speed,imuYawRateRadS: yaw)
                    observation.allObstacles = motion.trackedObstacles
                    let decision = self.budget.coordinate(obstacleResult: observation,kinematicsResult: motion)
                    let result = observation
                    if self.health.finish(ticket,decision) {
                        self.watchQueue.async { self.latest = (key,result) }
                    } else { self.generation = nil }
                }
            }
        }
        camera.onTorchToggled = { on in audio.playEarcon(type: on ? "FLASH_ON" : "FLASH_OFF") }
        audio.start(health: health)
        camera.start()
        imu.startMotionTracking()
        let timer = DispatchSource.makeTimerSource(queue: watchQueue)
        self.timer = timer
        timer.schedule(deadline: .now(),repeating: Config.healthCheck)
        timer.setEventHandler { [weak self] in
            guard let self = self else { return }
            let state = self.health.snapshot()
            audio.update(decision: self.health.output())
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
        health.setPaused(value || !lifecycleActive)
        audio?.update(decision: health.output())
    }
    func setLifecycleActive(_ value: Bool) {
        lifecycleActive = value
        health.setPaused(userPaused || !value)
        audio?.update(decision: health.output())
    }
    func setMuted(_ value: Bool) { health.setMuted(value) }

    func stop(camera: CameraTorchManager, audio: SpatialAudioEngine, imu: IMUManager) {
        started = false
        lifecycleActive = false
        health.setPaused(true)
        timer?.cancel()
        timer = nil
        camera.stop()
        audio.stop()
        imu.stopMotionTracking()
    }
}
