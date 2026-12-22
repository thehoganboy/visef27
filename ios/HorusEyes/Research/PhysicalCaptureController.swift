import Foundation
import Combine
import UIKit
import CoreVideo
import CoreImage
import ImageIO
import UniformTypeIdentifiers
import CryptoKit
import Darwin

final class PhysicalCaptureController: ObservableObject {
    let enabled: Bool
    @Published var status="NOT_ENABLED"
    @Published var count=0
    @Published var sessionID=""
    private var store: PhysicalSessionStore?
    private let lock=NSLock()
    private var request: (String,[String:Any],UInt64)?
    private var inflight=false
    private var active=true
    private lazy var context=CIContext()
    init() {
        #if DEBUG
        enabled=ProcessInfo.processInfo.arguments.contains("--physical-benchmark")
        #else
        enabled=false
        #endif
        guard enabled else {return}
        do {
            let parent=FileManager.default.urls(for:.documentDirectory,in:.userDomainMask)[0].appendingPathComponent("physical-benchmark")
            #if targetEnvironment(simulator)
            let kind="EMULATOR"
            #else
            let kind="PHYSICAL_PHONE"
            #endif
            var system=utsname();uname(&system)
            let capacity=MemoryLayout.size(ofValue:system.machine)
            let machine=withUnsafePointer(to:&system.machine) {p in p.withMemoryRebound(to:CChar.self,capacity:capacity) {String(cString:$0)}}
            let store=try PhysicalSessionStore(parent:parent,device:["kind":kind,"model":machine,"os":UIDevice.current.systemVersion],hash:{data in SHA256.hash(data:data).map {String(format:"%02x",$0)}.joined()})
            var dir=store.directory;var values=URLResourceValues();values.isExcludedFromBackup=true;try dir.setResourceValues(values)
            self.store=store;sessionID=store.id;status="READY"
            store.onChange={ [weak self,weak store] in DispatchQueue.main.async {
                guard let self=self,let store=store else {return}
                self.count=store.count;self.status=store.error.isEmpty ? "READY":"INCOMPLETE: \(store.error)"
            }}
        } catch {status="STORAGE_UNAVAILABLE: \(error)"}
    }
    func capture(scene: String,geometry: String,reference: String) {
        lock.lock();defer {lock.unlock()}
        guard enabled,active,!inflight,request==nil,let store=store else {status="BUSY/PAUSED/UNAVAILABLE";return}
        guard let cm=Double(reference),cm.isFinite,cm>0,!scene.isEmpty,!geometry.isEmpty else {status="INVALID_REFERENCE_OR_SETUP";return}
        let hint: [String:Any] = ["scene_id":scene,"geometry_id":geometry,"reference_cm":cm,"lighting":"UNMEASURED"]
        do {
            let key=try store.reserve(hint);request=(key,hint,store.epoch());status="REQUESTED"
            DispatchQueue.main.asyncAfter(deadline:.now()+2) {
                self.lock.lock();let expired=self.request?.0==key;if expired {self.request=nil};self.lock.unlock()
                if expired {store.cancel(key,reason:"NO_FRAME_WITHIN_2_SECONDS");self.status="INCOMPLETE: camera timeout"}
            }
        } catch {status="WRITE_FAILURE: \(error)"}
    }
    // Called on the camera owner; one retained source buffer until inference finishes.
    func frame(_ buffer: CVPixelBuffer,key: UInt64,source: Double,host: Double?,arrival: Double,intrinsics: Data?,
               camera: [String:Any],imu: IMUManager,depth: DepthEngine,owner: DispatchQueue) {
        lock.lock()
        if enabled && active {store?.observeFrame(arrival)}
        guard enabled,active,let r=request,let store=store,!inflight,store.claim(r.0,frame:key,epoch:r.2) else {lock.unlock();return}
        request=nil;inflight=true
        let frozen=imu.physicalSnapshot(host:host)
        let arrivalUTC=ISO8601DateFormatter().string(from:Date())
        lock.unlock()
        // CVPixelBuffer is strongly retained by this bounded in-flight block. It is not
        // accessed after release or retained as a pointer into a recycled camera buffer.
        owner.async {
            let copyStart=DispatchTime.now().uptimeNanoseconds
            let image=CIImage(cvPixelBuffer:buffer)
            let rgb=self.context.createCGImage(image,from:image.extent)
            let copyMS=Double(DispatchTime.now().uptimeNanoseconds-copyStart)/1e6
            let (inference,raw)=depth.physicalInference(buffer)
            var transform: Any=NSNull()
            if let size=inference["model_input_size"] as? [Int] {
                let sx=Double(size[0])/Double(CVPixelBufferGetWidth(buffer)),sy=Double(size[1])/Double(CVPixelBufferGetHeight(buffer))
                transform=[sx,0,(sx-1)/2,0,sy,(sy-1)/2,0,0,1]
            }
            let accepted=store.submit(r.0,frame:key,epoch:r.2) {
                guard let rgb=rgb else {throw NSError(domain:"HE009.RGB_COPY",code:1)}
                let png=NSMutableData()
                guard let encoder=CGImageDestinationCreateWithData(png,UTType.png.identifier as CFString,1,nil) else {throw NSError(domain:"HE009.PNG",code:1)}
                CGImageDestinationAddImage(encoder,rgb,nil)
                guard CGImageDestinationFinalize(encoder) else {throw NSError(domain:"HE009.PNG_FINALIZE",code:1)}
                var files=["rgb":png as Data]
                if let raw=raw {
                    let body: [String:Any] = ["frame_id":key,"generation_id":r.2,"width":inference["output_width"]!,"height":inference["output_height"]!,
                        "values":raw.map { $0.isFinite ? $0 as Any:NSNull() }]
                    files["raw_disparity"]=try JSONSerialization.data(withJSONObject:body)
                }
                let metadata: [String:Any] = ["frame_id":key,"generation_id":r.2,"session_id":store.id,
                    "arrival_utc":arrivalUTC,"capture_hint":r.1,"camera_timestamp_s":source,
                    "camera_clock":"CMSAMPLEBUFFER_PTS","camera_host_s":host as Any? ?? NSNull(),"health_monotonic_s":arrival,
                    "camera_clock_conversion":"AVCaptureSession synchronizationClock to host; timing bound UNVERIFIED",
                    "camera":camera,"intrinsics_attachment_base64":intrinsics?.base64EncodedString() as Any? ?? NSNull(),"imu":frozen,
                    "image":["size":[rgb.width,rgb.height],"format":"DELIVERED_YUV_TO_LOSSLESS_RGB_PNG","orientation":"buffer up; camera connection orientation recorded",
                        "crop_applied":false,"model_transform":"Vision scaleFill; pixel-center calibration UNVERIFIED",
                        "original_to_model_3x3":transform,"model_input_size":inference["model_input_size"] ?? NSNull()],
                    "model":inference,"inference":inference,"timing_ms":["rgb_copy":copyMS]]
                return (metadata,files)
            }
            self.lock.lock();self.inflight=false;self.lock.unlock()
            DispatchQueue.main.async {
                self.count=store.count;self.status=accepted ? "WRITING":"DROPPED"
            }
        }
    }
    func pause(_ value: Bool) {
        lock.lock();active = !value;request=nil;lock.unlock()
        if value {store?.pause()};if let store=store {count=store.count;status=value ? "PAUSED":"READY"}
    }
    func export() {
        guard let store=store else {return}
        do {
            let directory=try store.exportDirectory();count=store.count;status="EXPORT_READY"
            let picker=UIDocumentPickerViewController(forExporting:[directory],asCopy:true)
            if let scene=UIApplication.shared.connectedScenes.first as? UIWindowScene,
               let root=scene.windows.first(where:{$0.isKeyWindow})?.rootViewController {root.present(picker,animated:true)}
        } catch {status="EXPORT_BUSY/ERROR: \(error)"}
    }
}
