// HorusEyes 2.0 — ContentView.swift
// ════════════════════════════════════════════════════════════════════════════════
// Landscape Live Camera AR HUD & Spatial Obstacle Tracking (Eyes-Free & Assistant Mode)
// Apple HIG, WCAG AAA High-Contrast, Real-time Neural Depth Feedback
// ════════════════════════════════════════════════════════════════════════════════

import SwiftUI
import AVFoundation

struct ContentView: View {
    // ── Pipeline Controllers ───────────────────────────────────────────────────
    @Environment(\.scenePhase) private var scenePhase
    @StateObject private var supervisor = PipelineSupervisor()
    @State private var healthPhase = HealthPhase.INITIALIZING
    @StateObject private var cameraManager = CameraTorchManager()
    @StateObject private var depthEngine = DepthEngine()
    @StateObject private var imuManager = IMUManager()
    @StateObject private var audioEngine = SpatialAudioEngine()


    // ── Observable Pipeline Telemetry (Internal States) ───────────────────────
    @State private var isSystemPaused: Bool = false
    @State private var isAudioMuted = false
    @State private var selectedDecision = BudgetDecision()
    @State private var trackedResult: ObstacleDetectionResult?
    @State private var safeDirection: String = "NONE"
    @State private var threatLevel: String = "UNKNOWN"
    @State private var guidanceState: String = "PATH_UNVERIFIED"
    @State private var currentDistCM: Float = 250.0
    @State private var currentVz: Float = 0.0
    @State private var currentTTC: Float = Float.infinity
    @State private var currentUncertainty: Float = 0.15
    @State private var currentCueMode: String = "MUTED"
    @State private var sectorDists: [String: Float] = ["LEFT": 250.0, "CENTER": 250.0, "RIGHT": 250.0]

    // ── Tactile Feedback ──────────────────────────────────────────────────────
    private let impactFeedbackHeavy = UIImpactFeedbackGenerator(style: .heavy)
    private let impactFeedbackMedium = UIImpactFeedbackGenerator(style: .medium)
    private let notificationFeedback = UINotificationFeedbackGenerator()

    var body: some View {
        GeometryReader { geo in
            ZStack {
                // ════════════════════════════════════════════════════════════
                // LAYER 0: Hardware-Accelerated Camera Preview Background
                // ════════════════════════════════════════════════════════════
                CameraPreviewView(session: cameraManager.session)
                    .ignoresSafeArea()

                // ════════════════════════════════════════════════════════════
                // LAYER 1: AR Bounding Boxes & Tracking Overlay (Cleaned)
                // ════════════════════════════════════════════════════════════
                TrackingOverlayView(
                    result: selectedDecision.evidenceState == "CURRENT" ? trackedResult : nil,
                    threatLevel: threatLevel,
                    safeDirection: safeDirection,
                    isPaused: isSystemPaused
                )

                // ════════════════════════════════════════════════════════════
                // LAYER 2: Non-Overlapping Landscape Peripheral HUD Bars
                // ════════════════════════════════════════════════════════════
                VStack {
                    // Top Bar: Unified Cockpit Header
                    HStack(spacing: 12) {
                        // Brand Identifier
                        HStack(spacing: 6) {
                            Circle()
                                .fill(LinearGradient(colors: [Color.cyan, Color.blue], startPoint: .topLeading, endPoint: .bottomTrailing))
                                .frame(width: 24, height: 24)
                                .overlay(
                                    Image(systemName: "eye.fill")
                                        .font(.system(size: 11, weight: .bold))
                                        .foregroundColor(.black)
                                )
                            Text("HORUSEYES")
                                .font(.system(size: 13, weight: .black, design: .rounded))
                                .foregroundColor(.white)
                        }
                        .padding(.horizontal, 10)
                        .padding(.vertical, 6)
                        .background(Color.black.opacity(0.75))
                        .clipShape(Capsule())
                        .overlay(Capsule().stroke(Color.white.opacity(0.2), lineWidth: 1))

                        Spacer()

                        // Center Escape Guidance Banner
                        if !isSystemPaused {
                            let isSafe = !selectedDecision.isActive
                            let bannerColor = warningColor
                            HStack(spacing: 8) {
                                Image(systemName: "exclamationmark.triangle.fill")
                                    .font(.system(size: 12, weight: .bold))
                                    .foregroundColor(bannerColor)
                                if isSafe {
                                    Text(selectedDecision.sensorFault ? "LỖI CẢM BIẾN" : "ĐƯỜNG CHƯA XÁC MINH")
                                        .font(.system(size: 12, weight: .black, design: .rounded))
                                        .foregroundColor(.white)
                                } else {
                                    Text(hazardLabel)
                                        .font(.system(size: 12, weight: .black, design: .rounded))
                                        .foregroundColor(bannerColor)
                                }
                            }
                            .padding(.horizontal, 14)
                            .padding(.vertical, 6)
                            .background(Color.black.opacity(0.85))
                            .clipShape(Capsule())
                            .overlay(Capsule().stroke(bannerColor.opacity(0.8), lineWidth: 1.5))
                            .shadow(color: bannerColor.opacity(0.3), radius: 6)
                        }

                        Spacer()

                        // Operational Status Capsule
                        HStack(spacing: 6) {
                            Circle()
                                .fill(warningColor)
                                .frame(width: 8, height: 8)
                                .shadow(color: warningColor, radius: 4)

                            Text(healthPhase.rawValue + (isAudioMuted ? " · MUTED" : ""))
                                .font(.system(size: 11, weight: .black, design: .rounded))
                                .foregroundColor(warningColor)
                        }
                        .padding(.horizontal, 10)
                        .padding(.vertical, 6)
                        .background(Color.black.opacity(0.75))
                        .clipShape(Capsule())
                        .overlay(Capsule().stroke(Color.white.opacity(0.2), lineWidth: 1))
                    }
                    .padding(.horizontal, 20)
                    .padding(.top, 8)

                    Spacer()

                    // Bottom Bar: Thumb Controls & 3-Sector Clearance Meter
                    HStack(alignment: .bottom, spacing: 12) {
                        // Left: Smart Flashlight Button
                        Button(action: toggleTorchState) {
                            HStack(spacing: 8) {
                                Image(systemName: cameraManager.isTorchActive ? "flashlight.on.fill" : "flashlight.off.fill")
                                    .font(.system(size: 16, weight: .bold))
                                    .foregroundColor(cameraManager.isTorchActive ? .yellow : .white)
                                Text(cameraManager.isTorchActive ? "ĐÈN BẬT" : "ĐÈN AUTO")
                                    .font(.system(size: 11, weight: .heavy, design: .rounded))
                                    .foregroundColor(.white)
                            }
                            .padding(.horizontal, 14)
                            .padding(.vertical, 10)
                            .background(Color.black.opacity(0.80))
                            .cornerRadius(14)
                            .overlay(RoundedRectangle(cornerRadius: 14).stroke(cameraManager.isTorchActive ? Color.yellow : Color.white.opacity(0.25), lineWidth: 1.2))
                            .shadow(color: cameraManager.isTorchActive ? Color.yellow.opacity(0.3) : Color.clear, radius: 6)
                        }
                        .accessibilityLabel("Bật tắt đèn pin thông minh")

                        Spacer()

                        // Center: 3-Sector Clearance Meter
                        if !isSystemPaused, let res = trackedResult {
                            HStack(spacing: 8) {
                                sectorPill(title: "TRÁI", distCM: res.sectorDists["LEFT"] ?? 250.0)
                                sectorPill(title: "GIỮA", distCM: res.sectorDists["CENTER"] ?? 250.0)
                                sectorPill(title: "PHẢI", distCM: res.sectorDists["RIGHT"] ?? 250.0)
                            }
                            .padding(.horizontal, 8)
                            .padding(.vertical, 6)
                            .background(Color.black.opacity(0.75))
                            .clipShape(Capsule())
                            .overlay(Capsule().stroke(Color.white.opacity(0.2), lineWidth: 1))
                        }

                        Spacer()

                        // Right: Pause / Resume Button
                        Button {
                            isAudioMuted.toggle()
                            supervisor.setMuted(isAudioMuted)
                        } label: {
                            Label(isAudioMuted ? "TẮT ÂM" : "ÂM THANH",
                                  systemImage: isAudioMuted ? "speaker.slash.fill" : "speaker.wave.2.fill")
                                .font(.system(size: 11,weight: .heavy))
                                .foregroundColor(.cyan)
                                .padding(12)
                                .background(Color.black.opacity(0.80))
                                .cornerRadius(14)
                        }
                        Button(action: togglePauseState) {
                            HStack(spacing: 8) {
                                Image(systemName: isSystemPaused ? "play.fill" : "pause.fill")
                                    .font(.system(size: 16, weight: .black))
                                    .foregroundColor(isSystemPaused ? .cyan : .orange)
                                Text(isSystemPaused ? "TIẾP TỤC" : "TẠM DỪNG")
                                    .font(.system(size: 11, weight: .heavy, design: .rounded))
                                    .foregroundColor(.white)
                            }
                            .padding(.horizontal, 14)
                            .padding(.vertical, 10)
                            .background(Color.black.opacity(0.80))
                            .cornerRadius(14)
                            .overlay(RoundedRectangle(cornerRadius: 14).stroke(isSystemPaused ? Color.cyan : Color.orange.opacity(0.8), lineWidth: 1.2))
                            .shadow(color: isSystemPaused ? Color.cyan.opacity(0.3) : Color.orange.opacity(0.25), radius: 8)
                        }
                        .accessibilityLabel(isSystemPaused ? "Tiếp tục quét" : "Tạm dừng quét")
                    }
                    .padding(.horizontal, 20)
                    .padding(.bottom, 10)
                }
            }
            .contentShape(Rectangle())
            // Eyes-free double-tap anywhere on screen toggles pause/resume
            .onTapGesture(count: 2) {
                togglePauseState()
            }
        }
        .overlay(alignment:.topTrailing) {
            if supervisor.physical.enabled {PhysicalCapturePanel(capture:supervisor.physical)}
        }
        .onAppear {
            startPipeline()
        }
        .onDisappear {
            stopPipeline()
        }
        .onChange(of: scenePhase) { phase in supervisor.setLifecycleActive(phase == .active) }
        .onReceive(supervisor.$presentation) { presentation in
            guard let presentation = presentation else { return }
            let status = presentation.health
            selectedDecision = status.decision
            trackedResult = presentation.observation
            healthPhase = status.phase
            safeDirection = status.decision.safeDirection
            threatLevel = status.decision.threatLevel
            guidanceState = status.decision.guidanceState
            currentDistCM = status.decision.distCM
            currentVz = status.decision.velocityZ
            currentTTC = status.decision.ttc
            currentCueMode = status.decision.cueMode
            sectorDists = presentation.observation?.sectorDists ?? [:]
        }
        .onReceive(NotificationCenter.default.publisher(for: UIDevice.orientationDidChangeNotification)) { _ in
            let orientation = UIApplication.shared.connectedScenes
                .compactMap { $0 as? UIWindowScene }
                .first?.interfaceOrientation ?? .landscapeRight
            cameraManager.updateVideoOrientation(for: orientation)
        }
    }

    // ── Sector Pill Subview ───────────────────────────────────────────────────
    private func sectorPill(title: String, distCM: Float) -> some View {
        let color = warningColor
        let distText = !distCM.isFinite ? "--" : distCM >= Config.distSafeCM ? ">2.5m" : "\(Int(distCM))cm"
        return HStack(spacing: 4) {
            Circle().fill(color).frame(width: 6, height: 6)
            Text("\(title): \(distText)")
                .font(.system(size: 10, weight: .black, design: .rounded))
                .foregroundColor(.white)
        }
        .padding(.horizontal, 8)
        .padding(.vertical, 4)
        .background(Color.black.opacity(0.60))
        .clipShape(Capsule())
    }

    private var warningColor: Color {
        if selectedDecision.threatLevel == "CRITICAL" { return .red }
        if selectedDecision.sensorFault || selectedDecision.evidenceState == "FAULT" { return .orange }
        switch selectedDecision.threatLevel {
        case "CRITICAL": return .red
        case "WARNING": return .orange
        default: return .gray
        }
    }

    // ── Pipeline Lifecycle ────────────────────────────────────────────────────
    private func startPipeline() {
        supervisor.start(camera: cameraManager,depth: depthEngine,audio: audioEngine,imu: imuManager)
    }
    private func stopPipeline() {
        supervisor.stop(camera: cameraManager,audio: audioEngine,imu: imuManager)
    }
    private func togglePauseState() {
        isSystemPaused.toggle()
        supervisor.setUserPaused(isSystemPaused)
    }

    private var hazardLabel: String {
        let range = selectedDecision.distCM.isFinite ? String(format: "%.0fcm", selectedDecision.distCM) : "--"
        let evidence = selectedDecision.evidenceState == "STALE" ? "VỊ TRÍ CUỐI" : "CẢNH BÁO"
        return "\(range) • \(evidence) \(hazardDirectionLabel(pan: selectedDecision.pan))"
    }

    private func hazardDirectionLabel(pan: Float) -> String {
        if pan < Float(-0.33) {
            return "BÊN TRÁI ◄"
        } else if pan > Float(0.33) {
            return "BÊN PHẢI ►"
        } else {
            return "TRỰC DIỆN ▲"
        }
    }

    private func toggleTorchState() {
        impactFeedbackMedium.impactOccurred()
        cameraManager.toggleManualTorch()
    }
}
