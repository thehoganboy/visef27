import SwiftUI
import AVFoundation
import UniformTypeIdentifiers

struct ContentView: View {
    @StateObject private var model = AdaptiveDepthManager()
    @State private var diagnosticsSheet = false
    @State private var calibrationSheet = false
    @State private var calibrationImporter = false
    @State private var calibrationError: String?
    @Environment(\.scenePhase) private var scenePhase
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    private var showingDepth: Bool {
        model.mode == .stereo && (model.showStereoDepth || model.showStereoDisparity)
    }

    var body: some View {
        ZStack {
            camera.ignoresSafeArea()
            GeometryReader { geometry in
                VStack {
                    HStack(alignment: .top) {
                        Menu {
                            Button { model.setMultiObjectTTC(false) } label: {
                                Label("ONLY", systemImage: model.multiObjectTTC ? "circle" : "checkmark.circle.fill")
                            }
                            Button { model.setMultiObjectTTC(true) } label: {
                                Label("MULTI", systemImage: model.multiObjectTTC ? "checkmark.circle.fill" : "circle")
                            }
                        } label: {
                            Image(systemName: "ellipsis")
                                .font(.title2.weight(.semibold))
                                .foregroundStyle(.white)
                                .frame(width: 52, height: 52)
                                .background(.regularMaterial, in: Circle())
                        }
                        .accessibilityLabel("Chế độ TTC")
                        .accessibilityValue(model.multiObjectTTC ? "MULTI" : "ONLY")
                        Spacer()
                        if model.researchEnabled { researchMenu }
                        Button { model.toggleFlashlight() } label: {
                            Image(systemName: model.deviceState.lit ? "flashlight.on.fill" : "flashlight.off.fill")
                                .font(.title2.weight(.semibold))
                                .foregroundStyle(model.deviceState.lit ? Color.yellow : .white)
                                .frame(width: 60, height: 60)
                                .background(.regularMaterial, in: Circle())
                        }
                        .disabled(!model.deviceState.available)
                        .opacity(model.deviceState.available ? 1 : 0.45)
                        .accessibilityLabel("Đèn pin")
                        .accessibilityValue(!model.deviceState.available ? "Không khả dụng" : model.deviceState.lit ? "Bật" : "Tắt")
                    }
                    .padding(.horizontal, 16)
                    Spacer()
                    if model.active {
                        DirectionIndicator(advisory: model.advisory, lifecycle: model.lifecycle, risk: model.risk)
                            .padding(.bottom, 12)
                    }
                    runControl(width: geometry.size.width * 0.88)
                }
                .padding(.vertical, 8)
            }
        }
        .background(Color.black.ignoresSafeArea())
        .preferredColorScheme(.dark)
        .sheet(isPresented: $calibrationSheet) { StereoCalibrationView(model: model) }
        .sheet(isPresented: $diagnosticsSheet) { diagnostics }
        .fileImporter(isPresented: $calibrationImporter, allowedContentTypes: [.json]) { result in
            do { try model.importStereoCalibration(result.get()) }
            catch let error as CocoaError where error.code == .userCancelled { return }
            catch { calibrationError = error.localizedDescription }
        }
        .alert("Calibration import", isPresented: Binding(get: { calibrationError != nil },
              set: { if !$0 { calibrationError = nil } })) {
            Button("OK", role: .cancel) { calibrationError = nil }
        } message: {
            Text(calibrationError ?? "")
        }
        .onAppear { if scenePhase == .active { model.appear() } }
        .onDisappear { model.disappear() }
        .onChange(of: scenePhase) { phase in
            if phase == .active { model.appear() }
            else { model.disappear() }
        }
        .onReceive(NotificationCenter.default.publisher(for: AVAudioSession.interruptionNotification)) { event in
            let type = event.userInfo?[AVAudioSessionInterruptionTypeKey] as? UInt
            if type == AVAudioSession.InterruptionType.began.rawValue { model.setActive(false) }
        }
    }

    private var camera: some View {
        ZStack(alignment: .bottom) {
            GeometryReader { geometry in
                if showingDepth {
                    let image = model.showStereoDepth ? model.stereoDepth : model.stereoDisparity
                    if let image {
                        Image(decorative: image, scale: 1)
                            .resizable().interpolation(.none).scaledToFit()
                            .frame(width: geometry.size.width, height: geometry.size.height)
                    } else {
                        Text(model.showStereoDepth ? "Calibrated depth unavailable" : "Disparity unavailable")
                            .font(.footnote)
                            .frame(maxWidth: .infinity, maxHeight: .infinity)
                    }
                } else if model.mode == .midas {
                    CameraPreviewView(session: model.camera.session)
                } else if let preview = model.preview {
                    Image(decorative: preview, scale: 1)
                        .resizable().scaledToFill()
                        .frame(width: geometry.size.width, height: geometry.size.height)
                }
            }
            .background(Color(white: 0.07))

            if !showingDepth {
                TrackingOverlayView(result: model.result, tracks: model.displayTracks, selectedID: model.selectedHazardID)
            }
        }
        .clipped()
    }

    private var researchMenu: some View {
        Menu {
            Button("Automatic selection") { model.useAutomaticSelection() }
            ForEach(DepthMode.allCases) { source in
                Button(source.rawValue) { model.select(source) }
                    .disabled(AdaptiveDepthManager.unsupported(source) != nil)
            }
            Button { diagnosticsSheet = true } label: { Label("Research diagnostics", systemImage: "waveform.path") }
            if model.lifecycle == .sensorFault {
                Button { model.retryCapture() } label: { Label("Restart camera", systemImage: "arrow.clockwise") }
            }
            if model.mode == .stereo {
                Button { openCalibration() } label: { Label("Acquire calibration dataset", systemImage: "viewfinder") }
                Button { calibrationImporter = true } label: { Label("Import calibration profile", systemImage: "square.and.arrow.down") }
            }
        } label: {
            Image(systemName: "ellipsis")
                .font(.headline)
                .frame(width: 44, height: 44)
                .background(.regularMaterial, in: Circle())
        }
        .accessibilityLabel("Camera options")
    }

    private func openCalibration() {
        model.setActive(false)
        model.showStereoDepth = false
        model.showStereoDisparity = false
        calibrationSheet = true
    }

    private func runControl(width: CGFloat) -> some View {
        Button(action: model.toggle) {
            runControlSurface(width: width)
        }
        .buttonStyle(.plain)
        .accessibilityHint(model.active ? "Dừng hướng dẫn và âm thanh" : "Bắt đầu hướng dẫn")
    }

    @ViewBuilder private func runControlSurface(width: CGFloat) -> some View {
        let label = Label(model.active ? "Tạm dừng" : "Bắt đầu",
                          systemImage: model.active ? "pause.fill" : "play.fill")
            .font(.title3.weight(.semibold))
            .foregroundStyle(.primary)
            .contentTransition(.opacity)
            .animation(reduceMotion ? nil : .easeInOut(duration: 0.18), value: model.active)
            .multilineTextAlignment(.center)
            .padding(.horizontal, 20)
            .padding(.vertical, 12)
            .frame(width: width)
            .frame(minHeight: 68)
            .contentShape(Capsule())

        #if compiler(>=6.2)
        if #available(iOS 26.0, *) {
            label.glassEffect(.regular.interactive())
        } else {
            legacyRunControlSurface(label)
        }
        #else
        legacyRunControlSurface(label)
        #endif
    }

    private func legacyRunControlSurface(_ label: some View) -> some View {
        label
            .background(.regularMaterial, in: Capsule())
            .overlay { Capsule().strokeBorder(.white.opacity(0.18), lineWidth: 1) }
    }

    private var diagnostics: some View {
        NavigationStack {
            Form {
                Section(model.mode.rawValue) {
                    Text(model.diagnostics.isEmpty ? "Waiting for frames" : model.diagnostics)
                        .font(.footnote.monospacedDigit())
                    Text(model.advisory.reasonCode)
                        .font(.caption.monospaced())
                    if model.mode == .stereo {
                        Text(model.stereoHealth.isEmpty ? "Waiting for synchronized capture" : model.stereoHealth)
                            .font(.footnote.monospacedDigit())
                        if let value = model.provisionalROICM {
                            Text("Unvalidated factory estimate, central region: \(value, specifier: "%.0f") cm")
                        }
                    }
                }
                if model.mode == .stereo {
                    Section("Stereo research controls") {
                        Toggle("Show disparity", isOn: $model.showStereoDisparity)
                            .onChange(of: model.showStereoDisparity) { if $0 { model.showStereoDepth = false } }
                        Toggle("Show calibrated depth", isOn: $model.showStereoDepth)
                            .onChange(of: model.showStereoDepth) { if $0 { model.showStereoDisparity = false } }
                        Picker("Delivery", selection: Binding(get: { model.stereoStrategy },
                               set: { model.configureStereo(strategy: $0, captureOnly: model.stereoCaptureOnly) })) {
                            ForEach(StereoDeliveryStrategy.allCases) { strategy in Text(strategy.rawValue).tag(strategy) }
                        }
                        Toggle("Capture only", isOn: Binding(get: { model.stereoCaptureOnly },
                               set: { model.configureStereo(strategy: model.stereoStrategy, captureOnly: $0) }))
                        Button("Capture synchronized pair") { model.captureStereoPair() }
                        if model.stereoPairFailed { Text("Pair unavailable") }
                        if let url = model.stereoPairURL { ShareLink("Share pair", item: url) }
                    }
                }
                Section("Telemetry") {
                    Button("Prepare CSV export") { model.prepareExport() }
                    if let url = model.exportURL { ShareLink("Share CSV", item: url) }
                }
            }
            .navigationTitle("Research diagnostics")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { Button("Done") { diagnosticsSheet = false } }
        }
    }
}

struct DirectionIndicator: View {
    let advisory: DirectionalAdvisory
    let lifecycle: PerceptionLifecycle
    let risk: PerceptionRisk

    var body: some View {
        if lifecycle == .running, let angle = advisory.drawableAngle(now: CACurrentMediaTime()) {
            Image(systemName: "arrow.up.circle.fill")
                .font(.system(size: 44, weight: .semibold))
                .symbolRenderingMode(.palette)
                .foregroundStyle(.black, risk == .critical ? Color.red : risk == .warning ? .orange : .white)
                .rotationEffect(.degrees(angle))
                .animation(.easeOut(duration: 0.12), value: angle)
                .accessibilityLabel(angle < -2 ? "Direction left" : angle > 2 ? "Direction right" : "Direction ahead")
        } else {
            Label(status.0, systemImage: status.1)
                .font(.callout.weight(.semibold))
                .foregroundStyle(status.2)
                .padding(.horizontal, 14)
                .padding(.vertical, 9)
                .background(.regularMaterial, in: Capsule())
        }
    }

    private var status: (String, String, Color) {
        if lifecycle == .initializing { return ("Đang khởi động", "hourglass", .white) }
        if advisory.isFreshStop(now: CACurrentMediaTime()) { return ("Dừng lại", "hand.raised.fill", .red) }
        if advisory.reasonCode == "awaiting_clearance" || advisory.reasonCode == "HAZARD_UNRESOLVED" {
            return ("Đang xác nhận lối đi", "hourglass", .white)
        }
        return ("Chưa đủ dữ liệu", "minus.circle", .white)
    }
}
