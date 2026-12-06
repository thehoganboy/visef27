import Foundation

@main struct DepthSourcePolicyTests {
    static func main() {
        var policy = DepthSourcePolicy()
        policy.configure(lidar: false, calibratedStereo: false)
        precondition(policy.preferred(hot: false) == .midas)
        policy.configure(lidar: false, calibratedStereo: true)
        precondition(policy.preferred(hot: false) == .stereo && policy.preferred(hot: true) == .midas)
        policy.configure(lidar: true, calibratedStereo: false)
        policy.begin(at: 0)
        precondition(policy.transition(from: .lidar, at: 1, hot: false) == nil)
        policy.observe(at: 1, usable: false, hazard: true, latencyMS: 200)
        precondition(policy.transition(from: .lidar, at: 1.5, hot: false, pressure: true) == nil)
        policy.observe(at: 3.1, usable: false, hazard: false, latencyMS: 10)
        precondition(policy.transition(from: .lidar, at: 3.1, hot: false) == .midas)
        var start = 3.1
        for failure in 1...3 {
            policy.begin(at: start)
            let retry = start + 30 * Double(failure) + 1
            policy.observe(at: retry - 1, usable: true, hazard: true, latencyMS: 30)
            precondition(policy.transition(from: .midas, at: retry - 0.5, hot: false) == nil)
            policy.observe(at: retry, usable: true, hazard: false, latencyMS: 30)
            let next = policy.transition(from: .midas, at: retry, hot: false)
            if failure == 3 { precondition(next == nil); break }
            precondition(next == .lidar)
            policy.begin(at: retry)
            precondition(policy.transition(from: .lidar, at: retry + 1, hot: false, failed: true) == .midas)
            start = retry + 1
        }
        policy.configure(lidar: true, calibratedStereo: true)
        policy.begin(at: 100)
        precondition(policy.transition(from: .lidar, at: 105, hot: false) == .stereo)
        policy.begin(at: 105)
        precondition(policy.transition(from: .stereo, at: 106, hot: false, pressure: true) == .midas)
        policy.configure(lidar: false, calibratedStereo: true)
        policy.begin(at: 5)
        policy.observe(at: 6, usable: true, hazard: false, latencyMS: 550)
        policy.observe(at: 8, usable: true, hazard: false, latencyMS: 550)
        precondition(policy.transition(from: .stereo, at: 8, hot: false) == .midas)
        print("PASS adaptive eligibility, sustained degradation, protected hazards, bounded retries, pressure and timing")
    }
}
