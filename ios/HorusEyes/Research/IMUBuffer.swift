import Foundation

struct InertialSample {
    let time: Double; let q: [Double]; let gravity: [Double]
    let angular: [Double]?; let acceleration: [Double]?
    let source: String; let timebase: String; let quality: String
    let timingUncertainty: Double?
}
struct InertialAlignment {
    let status: String; var q: [Double]?=nil; var age: Double?=nil; var timingBound: Double?=nil
    var observedHz: Double?=nil; var generation: UInt64=0; var interpolationBound: Double?=nil
}
struct InertialCapture { let alignment: InertialAlignment; let samples: [InertialSample]; let generation: UInt64 }
final class IMUBuffer {
    private let lock=NSRecursiveLock()
    private var samples=[InertialSample]()
    private var active=false; private var generation: UInt64=0
    private let capacity: Int; let maxAge: Double
    private var rejectedCount=0; private var overflowCount=0
    var rejected: Int { lock.lock(); defer { lock.unlock() }; return rejectedCount }
    var overflow: Int { lock.lock(); defer { lock.unlock() }; return overflowCount }
    init(capacity: Int=256,maxAge: Double=0.06) {
        precondition(capacity>=2 && maxAge.isFinite && maxAge>0)
        self.capacity=capacity; self.maxAge=maxAge
    }
    @discardableResult func start() -> UInt64 {
        lock.lock(); defer { lock.unlock() }
        if !active { active=true; samples.removeAll(keepingCapacity:true); generation += 1 }; return generation
    }
    func stop() {
        lock.lock(); defer { lock.unlock() }; active=false; samples.removeAll(keepingCapacity:true); generation += 1
    }
    func snapshot() -> [InertialSample] { lock.lock(); defer { lock.unlock() }; return samples }
    func append(_ s: InertialSample,lease: UInt64) -> Bool {
        lock.lock(); defer { lock.unlock() }
        let vectors=[s.gravity]+[s.angular,s.acceleration].compactMap { $0 }
        let validQuaternion=(try? InertialGeometry.quaternion(s.q)) != nil
        let validUncertainty=s.timingUncertainty.map { $0.isFinite && $0>=0 } ?? true
        guard validQuaternion,s.time.isFinite,s.time>=0,vectors.allSatisfy({ $0.count==3 && $0.allSatisfy({$0.isFinite}) }),
              sqrt(s.gravity.reduce(0) { $0+$1*$1 })>=1e-6,!s.source.isEmpty,!s.timebase.isEmpty,
              ["VALID","OS_FUSED_UNVALIDATED","SIMULATED"].contains(s.quality),validUncertainty else {
            rejectedCount+=1
            if active && lease==generation { samples.removeAll(keepingCapacity:true); generation+=1 }
            return false
        }
        guard active,lease==generation else { return false }
        if let last=samples.last,(s.source != last.source || s.timebase != last.timebase) {
            samples.removeAll(keepingCapacity:true); generation+=1; rejectedCount+=1; return false
        }
        if let last=samples.last,s.time<=last.time {
            rejectedCount+=1
            if s.time<last.time { samples.removeAll(keepingCapacity:true); generation+=1 }; return false
        }
        if samples.count==capacity { samples.removeFirst(); overflowCount+=1 }
        samples.append(s); return true
    }
    func capture(_ t: Double,timebase: String,verified: Bool,cameraUncertainty: Double?,angularRateBound: Double?=nil) -> InertialCapture {
        lock.lock(); defer { lock.unlock() }
        let aligned=at(t,timebase:timebase,verified:verified,cameraUncertainty:cameraUncertainty,angularRateBound:angularRateBound)
        return InertialCapture(alignment:aligned,samples:samples,generation:generation)
    }
    // SO(3) endpoint triangle routes; orientation and clock remain separate.
    static func interpolationBound(_ a: [Double],_ b: [Double],gap: Double,age: Double,rate: Double?) -> Double? {
        guard let rate=rate,rate.isFinite,rate>=0,gap.isFinite,gap>0,age.isFinite,age>=0,age<=gap,
              let qa=try? InertialGeometry.quaternion(a),let qb=try? InertialGeometry.quaternion(b) else { return nil }
        let dot=zip(qa,qb).reduce(0) { $0+$1.0*$1.1 }
        let theta=2*acos(min(1,abs(dot)))
        return min(.pi,(rate+theta/gap)*min(age,gap-age))
    }
    func at(_ t: Double,timebase: String,verified: Bool,cameraUncertainty: Double?,angularRateBound: Double?=nil) -> InertialAlignment {
        lock.lock(); let data=samples,running=active,epoch=generation; lock.unlock()
        func fail(_ reason: String) -> InertialAlignment { InertialAlignment(status:reason,generation:epoch) }
        guard verified,t.isFinite,cameraUncertainty.map({$0.isFinite && $0>=0}) ?? true else { return fail("UNSYNCED") }
        guard running,!data.isEmpty else { return fail("UNAVAILABLE") }
        if data.contains(where: {$0.timebase != timebase}) { return fail("UNSYNCED") }
        guard let a=data.last(where: {$0.time<=t}) else { return fail("UNAVAILABLE") }
        let age=t-a.time
        if age>maxAge { return fail("STALE") }
        let b=data.first(where: {$0.time>=t})
        if let b=b,b.time-a.time>maxAge { return fail("STALE") }
        guard let au=a.timingUncertainty,let cameraUncertainty=cameraUncertainty else { return fail("UNSYNCED") }
        if let b=b,b.timingUncertainty==nil { return fail("UNSYNCED") }
        let interpolate=b.map { $0.time>a.time } ?? false
        if interpolate,b!.time-a.time>maxAge { return fail("STALE") }
        let q=interpolate ? try? InertialGeometry.slerp(a.q,b!.q,age/(b!.time-a.time)) : try? InertialGeometry.quaternion(a.q)
        guard let q=q else { return fail("UNAVAILABLE") }
        let timing=cameraUncertainty+(interpolate ? max(au,b!.timingUncertainty!) : au)
        let motion: Double?
        if interpolate { motion=Self.interpolationBound(a.q,b!.q,gap:b!.time-a.time,age:age,rate:angularRateBound) }
        else if age==0 { motion=0 }
        else if let rate=angularRateBound,rate.isFinite,rate>=0 { motion=min(.pi,rate*age) }
        else { motion=nil }
        let gaps=zip(data,data.dropFirst()).map { $1.time-$0.time }.sorted()
        let median=gaps.isEmpty ? nil : gaps.count%2==1 ? gaps[gaps.count/2] : (gaps[gaps.count/2-1]+gaps[gaps.count/2])/2
        lock.lock(); let current=active && generation==epoch; lock.unlock()
        guard current else { return fail("UNAVAILABLE") }
        return InertialAlignment(status:interpolate ? "INTERPOLATED":"HELD",q:q,age:age,timingBound:timing,observedHz:median.map { 1/$0 },generation:epoch,interpolationBound:motion)
    }
}
