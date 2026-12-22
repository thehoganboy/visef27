// swift-tools-version: 5.9
import PackageDescription

let package = Package(
    name: "HorusSafety",
    platforms: [.macOS(.v13), .iOS(.v16)],
    products: [.library(name: "HorusSafety", targets: ["HorusSafety"])],
    targets: [
        .target(name: "LegacyAudioMailbox", path: "TestsSupport/LegacyAudioMailbox", publicHeadersPath: "include"),
        .target(name: "AudioMailbox", path: "AudioMailbox", publicHeadersPath: "include"),
        .target(name: "HorusSafety", dependencies: ["AudioMailbox"], path: "HorusEyes",
            exclude: ["HorusEyesApp.swift","Info.plist","UI","Kinematics/IMUManager.swift",
                      "Vision/DepthEngine.swift","Vision/CameraTorchManager.swift",
                      "Audio/SpatialAudioEngine.swift","Audio/AudioBridge.h","Health/PipelineSupervisor.swift","Research/PhysicalCaptureController.swift"],
            sources: ["Config.swift","Vision/ObstacleTypes.swift","Vision/SpecialHazards.swift","Vision/DepthPostprocessor.swift","Math/PchipInterpolator.swift","Kinematics/KinematicsEngine.swift","Kinematics/HazardPolicy.swift",
                      "Budget/AuditoryBudgetManager.swift","Audio/HazardPCMRenderer.swift","Audio/WarningCadence.swift","Health/SystemHealth.swift","Health/AudioRecovery.swift",
                      "Research/InertialGeometry.swift","Research/SweptAABB.swift","Research/IMUBuffer.swift","Research/PhysicalSessionStore.swift"]),
        .testTarget(name: "HorusSafetyTests", dependencies: ["HorusSafety","AudioMailbox","LegacyAudioMailbox"], path: "Tests")
    ]
)
