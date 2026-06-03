import Foundation

enum ViewRenderProbe {
    static func mark(_ name: String) {
        guard RenderProbeState.isEnabled else { return }
        RenderProbeState.shared.mark(name)
    }
}

private final class RenderProbeState {
    static let shared = RenderProbeState()
    static let isEnabled = ProcessInfo.processInfo.environment["AUTO_RESEARCH_RENDER_PROBE"] == "1"

    private let lock = NSLock()
    private var buckets: [String: [Date]] = [:]
    private let windowSeconds: TimeInterval = 10
    private let warningThreshold = 60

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
