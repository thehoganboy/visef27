import Foundation
import Combine
import CoreMotion
import CoreVideo
import CoreImage
import ImageIO
import UniformTypeIdentifiers

// Acquisition is debug opt-in. Raw inertial data is not a measured walking velocity.
final class IMUManager: ObservableObject {
    let buffer=IMUBuffer(capacity:Config.researchIMUCapacity,maxAge:Config.researchIMUInterval*Double(Config.researchIMUFreshnessIntervals))
    let researchEnabled: Bool
    private let manager=CMMotionManager()
    private let queue=OperationQueue()
    private let writer=DispatchQueue(label:"HE006.Capture")
    private let lock=NSLock()
    private var active=false
    private var generation: UInt64=0
    private var capturePending=false
    private var state="UNAVAILABLE"
    private let sessionID=UUID().uuidString
    init() {
        #if DEBUG
        researchEnabled=ProcessInfo.processInfo.arguments.contains("--imu-geometry-research") || ProcessInfo.processInfo.arguments.contains("--physical-benchmark")
        capturePending=researchEnabled && ProcessInfo.processInfo.arguments.contains("--capture-inertial-once")
        #else
        researchEnabled=false
        #endif
        queue.name="HE006.CoreMotion"; queue.maxConcurrentOperationCount=1
    }
    deinit { stopMotionTracking() }
    func startMotionTracking() {
        guard researchEnabled else { return }
        lock.lock()
        guard !active else { lock.unlock(); return }
        guard manager.isDeviceMotionAvailable else { state="MISSING_DEVICE_MOTION"; lock.unlock(); return }
        active=true; generation+=1; let epoch=generation; state="OS_FUSED_UNVALIDATED"
        manager.deviceMotionUpdateInterval=Config.researchIMUInterval
        manager.startDeviceMotionUpdates(using:.xArbitraryZVertical,to:queue) { [weak self] motion,error in
            guard let self=self else { return }
            self.lock.lock(); defer { self.lock.unlock() }
            guard self.active,self.generation==epoch else { return }
            guard let motion=motion,error==nil else { self.buffer.stop(); self.state="SENSOR_ERROR"; return }
            let a=motion.attitude.quaternion
            let q=[a.w,a.x,a.y,a.z]
            let g=[motion.gravity.x,motion.gravity.y,motion.gravity.z]
            guard let r=try? InertialGeometry.rotation(q),g.allSatisfy({$0.isFinite}),abs(sqrt(g.reduce(0) {$0+$1*$1})-1)<1e-3 else {
                self.buffer.stop(); self.state="INVALID_SENSOR"; return
            }
            let predicted=InertialGeometry.vector(InertialGeometry.transpose(r),[0,0,-1])
            guard zip(predicted,g).allSatisfy({abs($0.0-$0.1)<1e-3}) else {
                self.buffer.stop(); self.state="COORDINATE_UNVERIFIED"; return
            }
            let lease=self.buffer.start(), rate=motion.rotationRate,acc=motion.userAcceleration
            let sample=InertialSample(time:motion.timestamp,q:q,gravity:g.map {$0*9.80665},angular:[rate.x,rate.y,rate.z],
                acceleration:[acc.x*9.80665,acc.y*9.80665,acc.z*9.80665],source:"CORE_MOTION_X_ARBITRARY_Z_VERTICAL",
                timebase:"APPLE_HOST_TIME",quality:"OS_FUSED_UNVALIDATED",timingUncertainty:nil)
            self.state=self.buffer.append(sample,lease:lease) ? "OS_FUSED_UNVALIDATED":"SENSOR_SAMPLE_REJECTED"
        }
        lock.unlock()
    }
    func stopMotionTracking() {
        lock.lock(); active=false; generation+=1; state="PAUSED"; buffer.stop()
        manager.stopDeviceMotionUpdates()
        lock.unlock()
    }
    func frame(_ pixelBuffer: CVPixelBuffer,key: UInt64,source: Double,host: Double?,arrival: Double,intrinsics: Data?) {
        guard researchEnabled else { return }
        lock.lock()
        guard state != "PAUSED",capturePending else { lock.unlock(); return }
        capturePending=false; let status=state,acquisitionEpoch=generation,available=manager.isDeviceMotionAvailable
        // Lifecycle -> buffer lock order matches sensor callbacks and stop.
        let frozen=buffer.capture(host ?? .nan,timebase:"APPLE_HOST_TIME",verified:host != nil,cameraUncertainty:nil)
        let aligned=frozen.alignment,samples=frozen.samples,epoch=frozen.generation
        lock.unlock()
        writer.async {
            func json(_ value: Any?) -> Any { value ?? NSNull() }
            do {
                let directory=FileManager.default.urls(for:.documentDirectory,in:.userDomainMask)[0].appendingPathComponent("inertial-research").appendingPathComponent(self.sessionID)
                try FileManager.default.createDirectory(at:directory,withIntermediateDirectories:true)
                let image=CIImage(cvPixelBuffer:pixelBuffer),context=CIContext(options:[.useSoftwareRenderer:true])
                guard let rgb=context.createCGImage(image,from:image.extent),
                      let destination=CGImageDestinationCreateWithURL(directory.appendingPathComponent("rgb.png") as CFURL,UTType.png.identifier as CFString,1,nil) else { return }
                CGImageDestinationAddImage(destination,rgb,nil)
                guard CGImageDestinationFinalize(destination) else { return }
                let rows=samples.map { s -> [String:Any] in
                    ["timestamp_s":s.time,"quaternion_wxyz":s.q,"gravity_down_m_s2":s.gravity,
                     "angular_velocity_rad_s":json(s.angular),"linear_acceleration_m_s2":json(s.acceleration),
                     "angular_velocity_timestamp_s":s.time,"linear_acceleration_timestamp_s":s.time,
                     "generation":epoch,"source":s.source,"timebase":s.timebase,"quality":s.quality,"timestamp_uncertainty_s":json(s.timingUncertainty)]
                }
                let packet: [String:Any] = ["schema":1,"data_kind":"NATIVE_SENSOR_CAPTURE_UNVALIDATED","frame_id":key,
                    "camera_source_s":source,"camera_host_s":json(host),"health_arrival_s":arrival,
                    "camera_clock_conversion":"AVCaptureSession.synchronizationClock -> CMClockGetHostTimeClock",
                    "imu_status":status,"imu_alignment":aligned.status,"imu_samples":rows,"generation":epoch,
                    "session_id":self.sessionID,"imu_generation":aligned.generation,"sample_generation":epoch,
                    "acquisition_generation":acquisitionEpoch,"capture_consistency":"ATOMIC_IMU_EPOCH",
                    "imu_coordinate_frame":"DEVICE","world_reference":"X_ARBITRARY_Z_UP",
                    "sensor_availability":["device_motion":available],"sensor_accuracy":"OS_FUSED_UNVALIDATED",
                    "rgb":"rgb.png","width":CVPixelBufferGetWidth(pixelBuffer),"height":CVPixelBufferGetHeight(pixelBuffer),
                    "intrinsics_attachment_base64":json(intrinsics?.base64EncodedString()),
                    "intrinsics_provenance":"CoreMedia CameraIntrinsicMatrix for delivered buffer; rectification/uncertainty UNVERIFIED",
                    "requested_imu_interval_s":Config.researchIMUInterval,"freshness_max_age_s":self.buffer.maxAge,
                    "camera_to_device":NSNull(),"transform_version":NSNull(),"camera_height_m":NSNull(),"height_bound_m":NSNull(),
                    "ground_contact_reference":NSNull(),"measured_distance_m":NSNull(),"calibration_status":"UNVERIFIED","geometry_status":"UNAVAILABLE"]
                try JSONSerialization.data(withJSONObject:packet,options:[.prettyPrinted,.sortedKeys]).write(to:directory.appendingPathComponent("capture.json"),options:.atomic)
            } catch { print("[HE006] Explicit capture failed: \(error)") }
        }
    }
    func physicalSnapshot(host: Double?) -> [String:Any] {
        lock.lock();defer {lock.unlock()}
        let frozen=buffer.capture(host ?? .nan,timebase:"APPLE_HOST_TIME",verified:host != nil,cameraUncertainty:nil)
        return ["capture_consistency":"ATOMIC_IMU_EPOCH","generation":frozen.generation,
            "imu_generation":frozen.generation,"sample_generation":frozen.generation,"imu_alignment":frozen.alignment.status,
            "imu_status":state,"world_reference":"X_ARBITRARY_Z_UP","timestamp_uncertainty_s":NSNull(),
            "imu_samples":frozen.samples.map {s -> [String:Any] in ["timestamp_s":s.time,"quaternion_wxyz":s.q,
                "gravity_down_m_s2":s.gravity,"angular_velocity_rad_s":s.angular as Any? ?? NSNull(),"timebase":s.timebase,
                "source":s.source,"linear_acceleration_m_s2":s.acceleration as Any? ?? NSNull(),
                "angular_velocity_timestamp_s":s.time,"linear_acceleration_timestamp_s":s.time,
                "timestamp_uncertainty_s":s.timingUncertainty as Any? ?? NSNull(),
                "generation":frozen.generation,"quality":s.quality]}]
    }
}
