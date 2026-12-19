import XCTest
@testable import HorusSafety

final class InertialGeometryTests: XCTestCase {
    func array(_ r: [String:Any],_ key: String) -> [Double] { (r[key] as! [NSNumber]).map { $0.doubleValue } }
    func equal(_ a: [Double],_ b: [Double]) { XCTAssertEqual(a.count,b.count); for (x,y) in zip(a,b) { XCTAssertEqual(x,y,accuracy:1e-6) } }
    func sample(_ t: Double,_ uncertainty: Double?=0.001) -> InertialSample {
        InertialSample(time:t,q:[1,0,0,0],gravity:[0,0,-9.80665],angular:nil,acceleration:nil,source:"SIMULATED",timebase:"SIM",quality:"SIMULATED",timingUncertainty:uncertainty)
    }
    func testSharedMathAndAlignment() throws {
        let path=URL(fileURLWithPath:#filePath).deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent().appendingPathComponent("tests/he006_geometry_cases.json")
        let root=try JSONSerialization.jsonObject(with:Data(contentsOf:path)) as! [String:Any]
        for c in root["cases"] as! [[String:Any]] {
            let r=c["input"] as! [String:Any]
            switch c["kind"] as! String {
            case "ground":
                let e=c["expected"] as! [String:Any]
                let out=InertialGeometry.ground(k:array(r,"k"),g:array(r,"gravity"),p:array(r,"pixel"),height:r["height"] as! Double,bounds:array(r,"bounds"),contact:r["contact"] as! Bool,calibrated:r["calibrated"] as! Bool,transform:r["transform_valid"] as! Bool,rectified:r["rectified"] as! Bool,imuValid:r["imu_valid"] as! Bool,sync:r["sync"] as! String)
                XCTAssertEqual(out.status,e["status"] as! String,c["id"] as! String); XCTAssertEqual(out.reason,e["reason"] as? String)
                if let z=e["optical_m"] as? Double {
                    XCTAssertEqual(out.optical!,z,accuracy:1e-6); XCTAssertEqual(out.ray!,e["ray_m"] as! Double,accuracy:1e-6)
                    XCTAssertEqual(out.horizontal!,e["horizontal_m"] as! Double,accuracy:1e-6); equal(out.bounds!,array(e,"bounds_m"))
                }
            case "slerp": equal(try InertialGeometry.slerp(array(r,"a"),array(r,"b"),r["t"] as! Double),(c["expected"] as! [NSNumber]).map { $0.doubleValue })
            case "warp": equal(try InertialGeometry.warp(array(r,"k1"),array(r,"k2"),array(r,"q1"),array(r,"q2"),array(r,"pixel")),(c["expected"] as! [NSNumber]).map { $0.doubleValue })
            default: equal(try InertialGeometry.map((r["matrix"] as! [[NSNumber]]).flatMap { $0.map { $0.doubleValue } },array(r,"pixel")),(c["expected"] as! [NSNumber]).map { $0.doubleValue })
            }
        }
        for r in root["motion_bounds"] as! [[String:Any]] {
            let actual=IMUBuffer.interpolationBound(array(r,"a"),array(r,"b"),gap:r["gap"] as! Double,age:r["age"] as! Double,rate:r["rate"] as? Double)
            if let expected=r["expected"] as? Double { XCTAssertEqual(actual!,expected,accuracy:1e-10) }
            else { XCTAssertNil(actual) }
        }
        for r in root["alignment"] as! [[String:Any]] {
            let b=IMUBuffer(),lease=b.start()
            for t in array(r,"times") { _=b.append(sample(t,r["uncertainty"] as? Double),lease:lease) }
            XCTAssertEqual(b.at(r["query"] as! Double,timebase:r["base"] as! String,verified:r["clock"] as! Bool,cameraUncertainty:0).status,r["expected"] as! String)
        }
    }
    func testLifecycleFaultsAndBoundedBuffer() {
        let b=IMUBuffer(capacity:3),lease=b.start(); XCTAssertEqual(lease,b.start())
        for i in 0...7 { XCTAssertTrue(b.append(sample(Double(i)*0.02),lease:lease)) }
        XCTAssertEqual(b.snapshot().count,3); XCTAssertEqual(b.overflow,5)
        XCTAssertFalse(b.append(sample(0.14),lease:lease)); XCTAssertFalse(b.append(sample(0.01),lease:lease)); XCTAssertTrue(b.snapshot().isEmpty)
        XCTAssertFalse(b.append(sample(0.2),lease:lease)); b.stop(); let next=b.start()
        XCTAssertFalse(b.append(sample(.nan),lease:next)); XCTAssertFalse(b.append(sample(.infinity),lease:next))
        XCTAssertFalse(b.append(sample(0.3),lease:lease)); let recovered=b.start()
        XCTAssertTrue(b.append(sample(0.3),lease:recovered)); b.stop()
        XCTAssertEqual(b.at(0.3,timebase:"SIM",verified:true,cameraUncertainty:0).status,"UNAVAILABLE")
    }
    func testConcurrentSnapshotsAndOneHundredEpochs() {
        let b=IMUBuffer(capacity:8)
        for i in 0..<100 {
            let epoch=b.start(); XCTAssertEqual(epoch,b.start()); XCTAssertTrue(b.append(sample(Double(i)),lease:epoch)); b.stop()
        }
        let epoch=b.start()
        DispatchQueue.concurrentPerform(iterations:200) { i in
            if i%2==0 { _=b.append(self.sample(Double(i)*0.001),lease:epoch) }
            else { _=b.at(Double(i)*0.001,timebase:"SIM",verified:true,cameraUncertainty:0); _=b.snapshot(); _=b.rejected }
        }
        XCTAssertLessThanOrEqual(b.snapshot().count,8)
    }
    func testAtomicCaptureAndMotionBudgets() {
        let b=IMUBuffer(),epoch=b.start()
        XCTAssertTrue(b.append(sample(1,0),lease:epoch)); XCTAssertTrue(b.append(sample(1.02,0),lease:epoch))
        XCTAssertEqual(b.at(1,timebase:"SIM",verified:true,cameraUncertainty:0,angularRateBound:1).interpolationBound!,0,accuracy:1e-10)
        XCTAssertEqual(b.at(1.01,timebase:"SIM",verified:true,cameraUncertainty:0,angularRateBound:1).interpolationBound!,0.01,accuracy:1e-10)
        let held=b.at(1.03,timebase:"SIM",verified:true,cameraUncertainty:0,angularRateBound:1)
        XCTAssertEqual(held.timingBound!,0,accuracy:1e-10); XCTAssertEqual(held.interpolationBound!,0.01,accuracy:1e-10)
        for rate: Double? in [nil,-1,.nan,.infinity] {
            XCTAssertNil(b.at(1.01,timebase:"SIM",verified:true,cameraUncertainty:0,angularRateBound:rate).interpolationBound)
        }
        let frozen=b.capture(1.01,timebase:"SIM",verified:true,cameraUncertainty:0,angularRateBound:1); b.stop()
        XCTAssertEqual(frozen.samples.count,2); XCTAssertEqual(frozen.generation,frozen.alignment.generation)
        DispatchQueue.concurrentPerform(iterations:4) { worker in
            for _ in 0..<300 {
                if worker==0 {
                    b.stop(); let lease=b.start(); _=b.append(self.sample(Double(lease),0),lease:lease)
                    _=b.append(self.sample(.nan),lease:lease)
                    let recovered=b.start(); _=b.append(self.sample(Double(recovered),0),lease:recovered)
                }
                else {
                    let capture=b.capture(0,timebase:"SIM",verified:true,cameraUncertainty:0,angularRateBound:1)
                    XCTAssertEqual(capture.generation,capture.alignment.generation)
                    for s in capture.samples { XCTAssertEqual(s.time,Double(capture.generation)) }
                }
            }
        }
    }

}
