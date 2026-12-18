import Foundation

// One owner calls step. Native open/close operations stay off the independent health watchdog.
final class AudioRecovery {
    private let clock: () -> Double
    private let open: () throws -> Void
    private let close: () -> Void
    private let playing: () -> Bool
    private let progress: () -> UInt64
    private let health: SystemHealth
    private var opened = false
    private var retryAt = -Double.infinity
    private var lastProgress: UInt64 = 0
    private var lastAt: Double = 0

    init(health: SystemHealth, clock: @escaping () -> Double,
         open: @escaping () throws -> Void, close: @escaping () -> Void,
         playing: @escaping () -> Bool, progress: @escaping () -> UInt64) {
        self.health = health; self.clock = clock; self.open = open
        self.close = close; self.playing = playing; self.progress = progress
    }
    func step() {
        if clock() < retryAt { return }
        if !opened {
            do {
                try open()
                opened = true
                lastProgress = progress()
                lastAt = clock()
            } catch {
                close()
                health.audioFailure()
                retryAt = clock()+Config.healthRetry
                return
            }
        }
        let count = progress()
        if count != lastProgress {
            lastProgress = count
            lastAt = clock()
            health.audioProgress()
        }
        if !playing() || clock() >= lastAt+Config.healthDeadline { failed() }
    }
    func failed() {
        if opened { close() }
        opened = false
        health.audioFailure()
        retryAt = clock()+Config.healthRetry
    }
    func stop() {
        if opened { close() }
        opened = false
    }
}
