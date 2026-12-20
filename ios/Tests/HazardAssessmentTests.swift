import XCTest
@testable import HorusSafety
final class HazardAssessmentTests: XCTestCase {
 func testSharedPolicy() throws {
  let path=URL(fileURLWithPath:#filePath).deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent().appendingPathComponent("tests/he007_hazard_cases.json")
  let root=try JSONSerialization.jsonObject(with:Data(contentsOf:path)) as! [String:Any]
  for c in root["cases"] as! [[String:Any]] {
   let d=(c["distance_cm"] as? NSNumber)?.floatValue ?? Float.nan
   let t=c["closing_time_s"] as? String == "INF" ? Float.infinity : (c["closing_time_s"] as? NSNumber)?.floatValue ?? Float.nan
   XCTAssertEqual(HazardPolicy.classify(d,t,c["type"] as! String),c["expected"] as! String)
  }
 }
}
