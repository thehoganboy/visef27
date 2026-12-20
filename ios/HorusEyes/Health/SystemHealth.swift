import Foundation

enum HealthPhase: String { case INITIALIZING, OPERATIONAL, DEGRADED, FAULT, RECOVERING, PAUSED }
struct HealthTicket {
    let key: UInt64
    let capturedAt: Double
    let generation: UInt64
}
struct HealthSnapshot {
    let phase: HealthPhase
    let reasons: [String]
    let decision: BudgetDecision
    let frameKey: UInt64?
    let muted: Bool
    let audioFailed: Bool
}

// This lock protects short control-plane transitions. The real-time renderer uses the C mailbox.
final class SystemHealth {
    let clock: () -> Double
    private let lock = NSLock()
    private var audioMailbox: AudioDecisionMailbox?
    private let audioEnabled: Bool
    private var startedAt: Double
    private var audioAt: Double?
    private var audioError = false
    private var cameraAt: Double?
    private var cameraKey: UInt64?
    private var cameraError = false
    private var cameraUnobservable = false
    private var claimedKey: UInt64?
    private var generation: UInt64 = 0
    private var inflight: HealthTicket?
    private var proof: HealthTicket?
    private var latest = BudgetDecision()
    private var criticalGeneration: UInt64?
    private var lastCritical: (at: Double, decision: BudgetDecision)?
    private var inferenceError: String?
    private var audioRecoveredAt: Double?
    private var paused = false
    private var muted = false
    private var interrupted = false

    init(audioEnabled: Bool = true, clock: @escaping () -> Double = { Double(DispatchTime.now().uptimeNanoseconds)/1e9 }) {
        self.clock = clock
        self.audioEnabled = audioEnabled
        startedAt = clock()
    }
    private func locked<T>(_ body: () -> T) -> T {
        lock.lock()
        defer { lock.unlock() }
        return body()
    }
    @discardableResult func cameraFrame(_ key: UInt64, _ at: Double, visible: Bool = true) -> Bool {
        locked {
            let now = clock()
            guard key > 0, at.isFinite, at <= now, now < at+Config.healthDeadline,
                  cameraKey.map({ key > $0 }) != false, cameraAt.map({ at > $0 }) != false else { return false }
            cameraKey = key
            cameraAt = at
            cameraError = false
            if !visible && !cameraUnobservable { invalidate() }
            cameraUnobservable = !visible
            return true
        }
    }
    func cameraFailure() { locked {
        if !cameraError { cameraError = true; invalidate() }
    }}
    func audioProgress() { locked {
        let now = clock()
        if audioError || audioAt.map({ now >= $0+Config.healthDeadline }) == true {
            audioRecoveredAt = now
            interrupted = true
        }
        audioAt = now
        audioError = false
    }}
    func audioFailure() { locked { audioError = true; audioAt = nil } }
    func inferenceFailed(_ error: String = "INFERENCE_ERROR") { locked {
        inferenceError = error
        invalidate()
    }}
    func setPaused(_ value: Bool) { locked {
        defer { publishAudioLocked() }
        if value != paused {
            paused = value
            startedAt = clock()
            claimedKey = cameraKey
            invalidate()
            lastCritical = nil
        }
    }}
    func setMuted(_ value: Bool) { locked { muted = value; publishAudioLocked() } }
    private func invalidate() { generation &+= 1; proof = nil; interrupted = true }

    func begin(_ key: UInt64, _ at: Double) -> HealthTicket? { locked {
        guard !paused, !cameraError, !cameraUnobservable, inflight == nil,
              cameraKey == key, cameraAt == at, claimedKey.map({ key > $0 }) != false,
              clock() < at+Config.healthDeadline else { return nil }
        let ticket = HealthTicket(key: key,capturedAt: at,generation: generation)
        claimedKey = key
        inflight = ticket
        return ticket
    }}
    private func accepted(_ ticket: HealthTicket) -> Bool {
        inflight.map { $0.key == ticket.key && $0.generation == ticket.generation } == true &&
            ticket.generation == generation && !paused && !cameraError &&
            clock() < ticket.capturedAt+Config.healthDeadline
    }
    func canComplete(_ ticket: HealthTicket) -> Bool { locked { accepted(ticket) } }
    func discard(_ ticket: HealthTicket) { locked {
        if inflight?.key == ticket.key { inflight = nil }
    }}
    @discardableResult func finish(_ ticket: HealthTicket, _ decision: BudgetDecision? = nil, error: String? = nil) -> Bool {
        locked {
            defer { publishAudioLocked() }
            let valid = accepted(ticket)
            if inflight?.key == ticket.key { inflight = nil }
            guard valid else { return false }
            if let error = error {
                inferenceError = error
                invalidate()
                return false
            }
            guard let decision = decision else { return false }
            if decision.sensorFault || decision.evidenceState == "FAULT" {
                inferenceError = "VISUAL_EVIDENCE"
                invalidate()
                return false
            }
            inferenceError = nil
            proof = ticket
            latest = decision
            if decision.isActive && decision.threatLevel == "CRITICAL" {
                if decision.evidenceState == "CURRENT" {
                    lastCritical = (ticket.capturedAt,decision)
                    criticalGeneration = ticket.generation
                }
            } else if let seen = lastCritical {
                let verifiedUpdate = ticket.generation == criticalGeneration && decision.evidenceState == "CURRENT" &&
                    decision.activeObstacleID == seen.decision.activeObstacleID &&
                    ["WARNING","SAFE"].contains(decision.threatLevel)
                if clock() >= seen.at+Config.coastingDuration || verifiedUpdate { lastCritical = nil }
            }
            return true
        }
    }
    func output() -> BudgetDecision {
        let state = snapshot()
        var decision = state.decision
        if state.muted { decision.isActive = false; decision.cueMode = "MUTED"; decision.sensorFault = false }
        return decision
    }
    func snapshot() -> HealthSnapshot { locked { snapshotLocked(clock()) } }

    // Every production publication holds the same control-plane lock as acceptance and pause.
    // The audio callback only tries the C mailbox; it never takes this lock.
    func attachAudio(_ mailbox: AudioDecisionMailbox) { locked {
        audioMailbox = mailbox
        publishAudioLocked()
    }}
    @discardableResult func refreshAudio() -> HealthSnapshot { locked {
        let now = clock()
        let state = snapshotLocked(now)
        publishAudioLocked(state)
        return state
    }}
    private func publishAudioLocked() {
        guard audioMailbox != nil else { return }
        publishAudioLocked(snapshotLocked(clock()))
    }
    private func publishAudioLocked(_ state: HealthSnapshot) {
        guard let mailbox = audioMailbox else { return }
        let silenced = state.phase == .PAUSED || state.muted
        var decision = state.decision
        if silenced { decision.isActive = false; decision.sensorFault = false; decision.cueMode = "MUTED" }
        let deadline: Double
        if silenced || (!decision.isActive && decision.sensorFault) { deadline = .infinity }
        else if decision.isActive && decision.threatLevel == "CRITICAL", let seen = lastCritical {
            deadline = seen.at+Config.coastingDuration
        } else { deadline = (proof?.capturedAt ?? startedAt)+Config.healthDeadline }
        mailbox.publish(decision,expiresAt: deadline,silenced: silenced)
    }
    private func snapshotLocked(_ now: Double) -> HealthSnapshot {
        let deadline = Config.healthDeadline
        let cameraWait = cameraAt == nil
        let cameraFailed = cameraError || now >= (cameraAt ?? startedAt)+deadline
        let audioWait = audioEnabled && audioAt == nil
        let audioFailed = audioEnabled && (audioError || now >= (audioAt ?? startedAt)+deadline)
        let current = proof
        let fresh = current.map { now < $0.capturedAt+deadline } == true
        let working = inflight.map { now < $0.capturedAt+deadline } == true
        let overdue = inflight != nil && !working
        let inferenceFailed = overdue || (!fresh && !working && now >= (current?.capturedAt ?? startedAt)+deadline)
        let retained = lastCritical.map { seen in
            latest.evidenceState != "CURRENT" || latest.activeObstacleID != seen.decision.activeObstacleID ||
                latest.threatLevel != "CRITICAL"
        } == true
        let expiredCoast = latest.evidenceState == "STALE" &&
            lastCritical.map({ now < $0.at+Config.coastingDuration }) != true
        let evidenceError = inferenceError ?? (cameraUnobservable ? "VISUAL_EVIDENCE" :
            expiredCoast || retained ? "TRACK_LOST" : nil)
        var reasons: [String] = []
        if cameraFailed { reasons.append("CAMERA") }
        if audioFailed { reasons.append("AUDIO") }
        if let evidenceError = evidenceError { reasons.append(evidenceError) }
        else if inferenceFailed && !cameraFailed { reasons.append("INFERENCE_TIMEOUT") }
        let hardFault = cameraFailed || audioFailed || overdue || reasons.contains("INFERENCE_TIMEOUT") ||
            inferenceError == "INFERENCE_ERROR"
        let phase: HealthPhase
        if paused { phase = .PAUSED }
        else if hardFault { phase = .FAULT; interrupted = true }
        else if evidenceError != nil { phase = .DEGRADED; interrupted = true }
        else if fresh && !audioWait && !cameraWait &&
            audioRecoveredAt.map({ current!.capturedAt > $0 }) != false { phase = .OPERATIONAL; interrupted = true }
        else { phase = interrupted ? .RECOVERING : .INITIALIZING }
        if hardFault && current != nil && (cameraFailed || overdue) { proof = nil }
        let stale = lastCritical.map { now < $0.at+Config.coastingDuration } == true
        let failed = [.FAULT,.DEGRADED,.RECOVERING].contains(phase)
        let live = phase == .OPERATIONAL && (latest.evidenceState != "STALE" || stale)
        // Confirmed hazards must reach the first callback even before PCM readiness is acknowledged.
        // Audio readiness still prevents an OPERATIONAL phase.
        let startingCritical = phase == .INITIALIZING && fresh && latest.isActive &&
            latest.threatLevel == "CRITICAL" && latest.evidenceState == "CURRENT"
        var decision = BudgetDecision()
        if live || startingCritical { decision = latest }
        else if failed && stale, let seen = lastCritical {
            decision = seen.decision
            decision.evidenceState = "STALE"
            if !decision.hazardEvidence.isEmpty { decision.hazardEvidence["evidence_status"]="STALE" }
            decision.evidenceAgeSeconds = now-seen.at
            decision.sensorFault = true
            decision.safeDirection = "NONE"
            decision.guidanceState = "HAZARD_DETECTED"
            decision.suppressedObstacles = []
            decision.suppressedCount = 0
        } else if failed { decision = BudgetDecision(evidenceState: "FAULT",sensorFault: true) }
        return HealthSnapshot(phase: phase,reasons: reasons,decision: decision,
            frameKey: live ? current?.key : nil,muted: muted,audioFailed: audioFailed)
    }
}
