import Darwin
import Foundation

struct RuntimeRecord: Decodable, Equatable {
    let schemaVersion: Int?
    let runID: String?
    let enginePID: Int?
    let enginePGID: Int?
    let activeChildPID: Int?
    let activeChildPGID: Int?
    let activeStage: String?
    let status: ThreadStatus?
    let startedAt: String?
    let lastHeartbeatAt: String?
    let exitCode: Int?
    let lastError: String?

    enum CodingKeys: String, CodingKey {
        case schemaVersion = "schema_version"
        case runID = "run_id"
        case enginePID = "engine_pid"
        case enginePGID = "engine_pgid"
        case activeChildPID = "active_child_pid"
        case activeChildPGID = "active_child_pgid"
        case activeStage = "active_stage"
        case status
        case startedAt = "started_at"
        case lastHeartbeatAt = "last_heartbeat_at"
        case exitCode = "exit_code"
        case lastError = "last_error"
    }

    static func load(from workspaceURL: URL) -> RuntimeRecord? {
        let url = workspaceURL
            .appendingPathComponent("control", isDirectory: true)
            .appendingPathComponent("runtime.json")
        guard let data = try? Data(contentsOf: url) else { return nil }
        return try? JSONDecoder().decode(RuntimeRecord.self, from: data)
    }

    func heartbeatAgeSeconds(now: Date = Date()) -> TimeInterval? {
        guard let lastHeartbeatAt,
              let date = ISO8601DateFormatter.autoResearch.date(fromAutoResearch: lastHeartbeatAt)
        else {
            return nil
        }
        return max(0, now.timeIntervalSince(date))
    }

    func isLive(now: Date = Date(), heartbeatStaleAfter seconds: TimeInterval? = 30) -> Bool {
        guard let enginePID, enginePID > 0, Self.pidIsLive(enginePID) else {
            return false
        }
        guard let seconds else {
            return true
        }
        guard let age = heartbeatAgeSeconds(now: now), age <= seconds else {
            return false
        }
        return true
    }

    static func effectiveStatus(
        diskStatus: ThreadStatus,
        runtime: RuntimeRecord?,
        now: Date = Date(),
        heartbeatStaleAfter seconds: TimeInterval? = 30
    ) -> ThreadStatus {
        if diskStatus.isActive, runtime?.isLive(now: now, heartbeatStaleAfter: seconds) != true {
            return .interrupted
        }
        return diskStatus
    }

    static func pidIsLive(_ pid: Int) -> Bool {
        errno = 0
        return Darwin.kill(pid_t(pid), 0) == 0 || errno == EPERM
    }
}

extension ISO8601DateFormatter {
    static let autoResearch: ISO8601DateFormatter = {
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return formatter
    }()

    static let autoResearchNoFractionalSeconds: ISO8601DateFormatter = {
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime]
        return formatter
    }()

    func date(fromAutoResearch text: String) -> Date? {
        date(from: text) ?? ISO8601DateFormatter.autoResearchNoFractionalSeconds.date(from: text)
    }
}
