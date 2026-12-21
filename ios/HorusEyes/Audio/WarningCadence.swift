import Foundation

// Render-owner-only storage; fixed allocation, no locking or I/O in observe/interval.
final class WarningCadence {
    private let rate: Double
    private let enabled: Bool
    private var ring: [UInt8]
    private(set) var counts: [Int64]=[0,0,0,0]
    private(set) var cumulative: [Int64]=[0,0,0,0]
    private(set) var frames: Int64=0
    var windowFrames: Int {ring.count}
    private var cursor=0
    private var identity: Int64=Int64.min
    private var episode=0.0
    private var distance: Float = .nan
    private var ttc: Float = .infinity
    private(set) var baselineInterval=0.0
    private(set) var scheduledInterval=0.0
    private(set) var reason="INITIALIZING"
    private(set) var safetyOverride="NONE"
    init(rate: Double,enabled: Bool=false) {
        self.rate=rate;self.enabled=enabled
        ring=Array(repeating:0,count:Int(rate*Config.audioOccupancyWindowSec))
    }
    func interval(_ base: Double,_ id: Int64,_ eligible: Bool,_ critical: Bool,_ fault: Bool,_ z: Float,_ t: Float) -> Double {
        let now=Double(frames)/rate;let fresh=id != identity
        let risk=(baselineInterval>0 && base<baselineInterval) || (z.isFinite && distance.isFinite && z<distance) || (t.isFinite && t<ttc)
        identity=id;distance=z;ttc=t
        safetyOverride=critical ? "CRITICAL":fault ? "FAULT":fresh ? "NEW_TARGET":risk ? "RISK_INCREASE":"NONE"
        if fresh || risk || !eligible || critical || fault { episode=now }
        reason = !enabled ? "BASELINE_RESEARCH_DISABLED":(!eligible ? "BASELINE_UNVERIFIED_OR_DEGRADED":"FIRST_ALERT_OR_STABILIZING")
        var result=base
        if enabled && eligible && !critical && !fault && now-episode>=Config.audioStableWarningSec {
            if Double(counts[0])/Double(ring.count)>Config.audioWarningTarget {
                result=max(base,min(Config.audioWarningMaxIntervalSec,2*base));reason="WARNING_SOFT_BUDGET"
            } else { reason="BASELINE_UNDER_TARGET" }
        }
        if critical { reason="CRITICAL_UNBUDGETED" } else if fault { reason="FAULT_UNBUDGETED" }
        baselineInterval=base;scheduledInterval=result;return result
    }
    func observe(_ left: Float,_ right: Float,_ category: UInt8,_ busLeft: Float,_ busRight: Float) {
        let flags: UInt8=(max(abs(left),abs(right))>Float(Config.audioOccupancyThreshold) ? 8:0) |
            (max(abs(busLeft),abs(busRight))>Float(Config.audioOccupancyThreshold) ? category:0)
        let old=ring[cursor]
        for j in 0..<4 { let bit: UInt8=1<<j;cumulative[j] += flags & bit != 0 ? 1:0;counts[j] += (flags & bit != 0 ? 1:0)-(old & bit != 0 ? 1:0) }
        ring[cursor]=flags;cursor=(cursor+1)%ring.count;frames += 1
    }
    // Render owner only, or after render has stopped. No concurrent UI inspection.
    func recentFlag(_ offsetFromEnd: Int) -> UInt8 { ring[(cursor-offsetFromEnd+ring.count)%ring.count] }
    static func fresh(_ at: Double?,_ now: Double) -> Bool {
        guard let at=at,at.isFinite,now.isFinite else {return false}
        return at<=now && now<at+Config.healthDeadline
    }
    static func eligible(_ d: BudgetDecision) -> Bool {
        let e=d.hazardEvidence
        guard let at=e["frame_timestamp_s"] as? Double,at.isFinite else {return false}
        guard let provenance=e["uncertainty_provenance"] as? String else {return false}
        return d.isActive && d.cueMode == "SHARP_PING" && d.threatLevel=="WARNING" && d.evidenceState=="CURRENT" && !d.sensorFault &&
            e["frame_timestamp_basis"] as? String=="HEALTH_MONOTONIC" && e["hazard_type"] as? String=="OBSTACLE" && e["calibration_trust"] as? String=="VERIFIED" && e["evidence_status"] as? String=="CURRENT" &&
            e["motion_status"] as? String=="NONCLOSING" && e["motion_uncertainty"] as? String=="VERIFIED_BOUNDED" &&
            !provenance.isEmpty && provenance != "UNKNOWN" && provenance != "NOT_QUANTIFIED" && e["numerical_validity"] as? String=="VALID" && e["visual_observability"] as? String=="OBSERVABLE"
    }
}
