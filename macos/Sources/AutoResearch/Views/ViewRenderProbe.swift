import Foundation

enum ViewRenderProbe {
    static func mark(_ name: String) {
        #if DEBUG
        guard ProcessInfo.processInfo.environment["AUTO_RESEARCH_RENDER_PROBE"] == "1" else {
            return
        }
        RenderProbeState.shared.mark(name)
        #endif
    }
}

#if DEBUG
private final class RenderProbeState {
    static let shared = RenderProbeState()

    private let lock = NSLock()
    private var buckets: [String: [Date]] = [:]
    private let windowSeconds: TimeInterval = 10
    private let warningThreshold = 120

    func mark(_ name: String) {
        let now = Date()
        lock.lock()
        defer { lock.unlock() }
        var values = buckets[name, default: []]
        values.append(now)
        values.removeAll { now.timeIntervalSince($0) > windowSeconds }
        buckets[name] = values
        if values.count == warningThreshold {
            NSLog("AutoResearch render probe: %@ rendered %d times in %.0fs", name, warningThreshold, windowSeconds)
        }
    }
}
#endif
