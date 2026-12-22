import Foundation

// Shared testable storage owner. UIKit/camera/crypto adapters live outside this core.
final class PhysicalSessionStore {
    let id=UUID().uuidString
    let directory: URL
    private let device: [String:Any]
    private let hash: (Data)->String
    private let write: (Data,URL)throws->Void
    private let lock=NSRecursiveLock()
    private let worker=DispatchQueue(label:"HE009.BoundedWriter")
    private var rows=[[String:Any]]()
    private var submitted=Set<String>()
    private var pending=0
    private var arrivals=0
    private var firstArrival: Double?
    private var lastArrival: Double?
    private var intervals=[Double]()
    private(set) var generation: UInt64=0
    private var failure=""
    var error: String {lock.lock();defer {lock.unlock()};return failure}
    var onChange: (() -> Void)?
    init(parent: URL,device: [String:Any],hash: @escaping (Data)->String,
         write: @escaping (Data,URL)throws->Void = {try $0.write(to:$1,options:.withoutOverwriting)}) throws {
        self.device=device;self.hash=hash;self.write=write
        directory=parent.appendingPathComponent(id)
        try FileManager.default.createDirectory(at:parent,withIntermediateDirectories:true)
        try FileManager.default.createDirectory(at:directory,withIntermediateDirectories:false)
        try persist()
    }
    private func persist() throws {
        let data=try JSONSerialization.data(withJSONObject:["schema_version":1,"session_id":id,
            "data_kind":device["kind"] as? String == "SYNTHETIC" ? "SYNTHETIC_CAPTURE":"NATIVE_CAPTURE_UNANNOTATED","device":device,"samples":rows,
            "profile":["arrival_count":arrivals,"first_arrival_s":firstArrival as Any? ?? NSNull(),"last_arrival_s":lastArrival as Any? ?? NSNull(),
                "arrival_intervals_s":intervals,"camera_driver_drops":"NOT_INSTRUMENTED"]],options:[.sortedKeys])
        try data.write(to:directory.appendingPathComponent("manifest.json"),options:.atomic)
    }
    var count: Int {lock.lock();defer {lock.unlock()};return rows.filter {$0["status"] as? String == "COMPLETE"}.count}
    var busy: Bool {lock.lock();defer {lock.unlock()};return pending>0}
    func epoch() -> UInt64 {lock.lock();defer {lock.unlock()};return generation}
    func observeFrame(_ at: Double) {
        lock.lock();defer {lock.unlock()}
        guard at.isFinite,lastArrival.map({at>$0}) ?? true else {return}
        if let last=lastArrival {if intervals.count==4096 {intervals.removeFirst()};intervals.append(at-last)}
        if firstArrival==nil {firstArrival=at};lastArrival=at;arrivals+=1
    }
    func cancel(_ key: String,reason: String) {
        lock.lock();defer {lock.unlock()}
        if let i=rows.firstIndex(where:{$0["sample_id"] as? String==key}),rows[i]["frame_id"]==nil,rows[i]["status"] as? String=="REQUESTED" {
            rows[i]["status"]="INCOMPLETE";rows[i]["error"]=reason;try? persist()
        }
    }
    func reserve(_ hint: [String:Any]) throws -> String {
        lock.lock();defer {lock.unlock()}
        guard pending<3 else {throw NSError(domain:"HE009.WRITER_BUSY",code:1)}
        let key=UUID().uuidString
        rows.append(["sample_id":key,"status":"REQUESTED","artifacts":[],"capture_hint":hint])
        do {try persist()} catch {rows.removeLast();self.failure=String(describing:error);throw error}
        return key
    }
    func claim(_ key: String,frame: UInt64,epoch: UInt64) -> Bool {
        lock.lock();defer {lock.unlock()}
        guard epoch==generation,let i=rows.firstIndex(where: {$0["sample_id"] as? String == key}),
              rows[i]["status"] as? String == "REQUESTED",rows[i]["frame_id"]==nil else {return false}
        rows[i]["frame_id"]=frame;rows[i]["generation_id"]=epoch;return true
    }
    @discardableResult func submit(_ key: String,frame: UInt64,epoch: UInt64,
                                   produce: @escaping ()throws->([String:Any],[String:Data])) -> Bool {
        lock.lock();defer {lock.unlock()}
        guard let i=rows.firstIndex(where: {$0["sample_id"] as? String == key}),
              rows[i]["status"] as? String == "REQUESTED",!submitted.contains(key),
              rows[i]["frame_id"] as? UInt64==frame,rows[i]["generation_id"] as? UInt64==epoch else {return false}
        if pending>=3 {rows[i]["status"]="DROPPED";rows[i]["error"]="WRITER_QUEUE_FULL";return false}
        submitted.insert(key);pending+=1
        worker.async {
            let start=DispatchTime.now().uptimeNanoseconds
            do {
                var (metadata,files)=try produce()
                metadata["session_id"]=self.id;metadata["frame_id"]=frame;metadata["generation_id"]=epoch
                files["evidence"]=try JSONSerialization.data(withJSONObject:metadata,options:[.sortedKeys])
                let dir=self.directory.appendingPathComponent(key)
                try FileManager.default.createDirectory(at:dir,withIntermediateDirectories:false)
                var artifacts=[[String:Any]]()
                for (role,data) in files {
                    guard ["rgb","raw_disparity","evidence"].contains(role) else {throw NSError(domain:"HE009.ROLE",code:1)}
                    let name=role=="rgb" ? "rgb.png":role+".json"
                    try self.write(data,dir.appendingPathComponent(name))
                    artifacts.append(["role":role,"path":key+"/"+name,"sha256":self.hash(data),"bytes":data.count,"frame_id":frame,"generation_id":epoch])
                }
                self.lock.lock();defer {self.lock.unlock()}
                self.rows[i]["artifacts"]=artifacts;self.rows[i]["status"]="COMPLETE"
                self.rows[i]["writer_ms"]=Double(DispatchTime.now().uptimeNanoseconds-start)/1e6
                try self.persist()
            } catch {
                self.lock.lock();self.rows[i]["status"]="INCOMPLETE";self.rows[i]["error"]=String(describing:error)
                self.failure=String(describing:error);try? self.persist();self.lock.unlock()
            }
            self.lock.lock();self.pending-=1;self.lock.unlock()
            self.onChange?()
        }
        return true
    }
    func pause() {
        lock.lock();defer {lock.unlock()};generation+=1
        for i in rows.indices where rows[i]["status"] as? String == "REQUESTED" && rows[i]["frame_id"]==nil {
            rows[i]["status"]="CANCELLED";rows[i]["error"]="PAUSED_BEFORE_FRAME"
        }
        do {try persist()} catch {self.failure=String(describing:error)}
    }
    func exportDirectory() throws -> URL {
        lock.lock();defer {lock.unlock()}
        guard pending==0 else {throw NSError(domain:"HE009.WRITER_BUSY",code:1)}
        try persist();return directory
    }
    func flush() {worker.sync {}}
}
