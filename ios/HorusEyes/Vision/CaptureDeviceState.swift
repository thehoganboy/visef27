import AVFoundation

struct CaptureDeviceState: Equatable {
    var available = false
    var lit = false
    var pressure = false

    /// Called by the capture owner, on its configuration queue.
    static func read(_ device: AVCaptureDevice?, toggle: Bool = false) -> Self {
        guard let device else { return Self() }
        let pressure = [.serious, .critical, .shutdown].contains(device.systemPressureState.level)
        let available = device.hasTorch && device.isTorchAvailable &&
            device.isTorchModeSupported(.on) && device.isTorchModeSupported(.off)
        if toggle, available {
            do {
                try device.lockForConfiguration()
                defer { device.unlockForConfiguration() }
                if device.isTorchActive { device.torchMode = .off }
                else { try device.setTorchModeOn(level: AVCaptureDevice.maxAvailableTorchLevel) }
            } catch { return Self(available: false, lit: device.isTorchActive, pressure: pressure) }
        }
        return Self(available: available, lit: device.isTorchActive, pressure: pressure)
    }
}
