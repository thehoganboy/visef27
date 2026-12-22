import XCTest
#if canImport(CryptoKit)
import CryptoKit
#endif
@testable import HorusSafety

final class PhysicalSessionTests: XCTestCase {
    #if canImport(CryptoKit)
    func testSameFrameSyntheticExportWithRealHash() throws {
        let root=URL(fileURLWithPath:#filePath).deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
        let base=ProcessInfo.processInfo.environment["HE009_EVIDENCE_DIR"].map {URL(fileURLWithPath:$0)} ?? FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let store=try PhysicalSessionStore(parent:base,device:["kind":"SYNTHETIC"],hash:{SHA256.hash(data:$0).map {String(format:"%02x",$0)}.joined()})
        let key=try store.reserve(["scene_id":"SYNTHETIC"]),epoch=store.epoch()
        XCTAssertTrue(store.claim(key,frame:1,epoch:epoch))
        let rgb=try Data(contentsOf:root.appendingPathComponent("tests/fixtures/he009/synthetic-0/rgb.png"))
        let data=try Data(contentsOf:root.appendingPathComponent("tests/fixtures/he009/synthetic-0/evidence.json"))
        let metadata=try JSONSerialization.jsonObject(with:data) as! [String:Any]
        XCTAssertTrue(store.submit(key,frame:1,epoch:epoch,produce:{(metadata,["rgb":rgb])}))
        store.flush();XCTAssertEqual(store.count,1)
        print("[HE009 Swift SYNTHETIC EXPORT] \(try store.exportDirectory().path); actual SHA-256/writer, not physical camera")
    }
    #endif
    func testSharedStorageFaultCases() throws {
        let path=URL(fileURLWithPath:#filePath).deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent().appendingPathComponent("tests/he009_capture_cases.json")
        let doc=try JSONSerialization.jsonObject(with:Data(contentsOf:path)) as! [String:Any]
        for name in doc["cases"] as! [String] {
            let parent=FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
            let fail=NSLock();var failing=false
            let store=try PhysicalSessionStore(parent:parent,device:["kind":"SYNTHETIC"],hash:{_ in String(repeating:"a",count:64)},write:{data,url in
                fail.lock();let bad=failing;fail.unlock()
                if bad {throw NSError(domain:"INJECTED_DISK_FULL_PERMISSION",code:1)}
                try data.write(to:url,options:.withoutOverwriting)
            })
            let key=try store.reserve(["scene_id":"SYNTHETIC"]),epoch=store.epoch()
            let entered=DispatchSemaphore(value:0),release=DispatchSemaphore(value:0)
            switch name {
            case "epoch_reject":store.pause();XCTAssertFalse(store.claim(key,frame:1,epoch:epoch))
            case "pause_cancel":store.pause();XCTAssertTrue(String(data:try Data(contentsOf:store.directory.appendingPathComponent("manifest.json")),encoding:.utf8)!.contains("CANCELLED"))
            case "new_session_unique":
                let other=try PhysicalSessionStore(parent:parent,device:["kind":"SYNTHETIC"],hash:{_ in "mock"})
                XCTAssertNotEqual(store.id,other.id)
            default:
                XCTAssertTrue(store.claim(key,frame:1,epoch:epoch))
                if name=="write_failure" {fail.lock();failing=true;fail.unlock()}
                let produce: ()throws->([String:Any],[String:Data]) = {
                    if name=="queue_bounded" {entered.signal();guard release.wait(timeout:.now()+3) == .success else {throw NSError(domain:"TEST_TIMEOUT",code:1)}}
                    return (["image":["size":[64,48]]],["rgb":Data([1,2,3])])
                }
                XCTAssertTrue(store.submit(key,frame:1,epoch:epoch,produce:produce))
                if name=="duplicate_submission" {XCTAssertFalse(store.submit(key,frame:1,epoch:epoch,produce:produce))}
                if name=="queue_bounded" {
                    XCTAssertEqual(entered.wait(timeout:.now()+3),.success)
                    for i in 2...3 {let k=try store.reserve([:]);XCTAssertTrue(store.claim(k,frame:UInt64(i),epoch:epoch));XCTAssertTrue(store.submit(k,frame:UInt64(i),epoch:epoch,produce:{([:],[:])}))}
                    XCTAssertThrowsError(try store.reserve([:]));release.signal()
                }
                store.flush()
                if name=="write_failure" {XCTAssertTrue(store.error.contains("INJECTED"))} else {XCTAssertGreaterThan(store.count,0)}
            }
            print("[HE009 Swift MOCK] \(name) PASS; injected hash/storage only; no native camera/inference claim")
        }
    }
}
