import Foundation

/// One JSON event from the Python engine, decoded out of the stdout/jsonl stream.
/// Each event has `type` and `ts`, plus arbitrary fields kept in `data`.
struct EngineEvent: Identifiable, Hashable {
    let id = UUID()
    let type: String
    let ts: String
    let data: [String: AnyCodable]

    static func == (lhs: EngineEvent, rhs: EngineEvent) -> Bool { lhs.id == rhs.id }
    func hash(into hasher: inout Hasher) { hasher.combine(id) }

    /// Stage label, if any (e.g. "lit_review" on stage_start / stage_end / claude_invocation).
    var stage: String? { data["stage"]?.asString }
    var message: String? { data["message"]?.asString }
    var status: String? { data["status"]?.asString }
    var costUSD: Double? { data["cost_usd"]?.asDouble }
    var tokensIn: Int? { data["tokens_in"]?.asInt }
    var tokensOut: Int? { data["tokens_out"]?.asInt }
    var durationSeconds: Double? { data["duration_s"]?.asDouble }
    var round: Int? { data["round"]?.asInt }
    var score: Int? { data["score"]?.asInt }
    var fatalFlaws: Int? { data["fatal_flaws"]?.asInt }
    var fatal: Bool? { data["fatal"]?.asBool }
    var manuscriptPath: String? { data["manuscript_path"]?.asString }
    var promptPreview: String? { data["prompt_preview"]?.asString }
    var exitCode: Int? { data["exit_code"]?.asInt }
    var artifactPath: String? { data["path"]?.asString }
    var promptPath: String? { data["prompt_path"]?.asString }
    var tracePath: String? { data["trace_path"]?.asString }
    var streamPath: String? { data["stream_path"]?.asString }
    var assistantTextPath: String? { data["assistant_text_path"]?.asString }
    var resultTextPath: String? { data["result_text_path"]?.asString }
    var absolutePath: String? { data["absolute_path"]?.asString }
    var date: Date? { ISO8601DateFormatter.autoResearch.date(fromAutoResearch: ts) }
    var outputFiles: [String] {
        guard let raw = data["output_files"]?.value as? [Any] else { return [] }
        return raw.compactMap { $0 as? String }
    }

    func localTimeString(timeZone: TimeZone = .autoupdatingCurrent) -> String {
        guard let date else {
            return Self.shortTimeFallback(ts)
        }
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.timeZone = timeZone
        formatter.dateFormat = "HH:mm:ss"
        return formatter.string(from: date)
    }

    var rawPrettyJSON: String {
        var full = data
        full["type"] = AnyCodable(type)
        full["ts"] = AnyCodable(ts)
        guard let encoded = try? JSONEncoder.prettySorted.encode(full),
              let text = String(data: encoded, encoding: .utf8)
        else {
            return "\(type) \(data)"
        }
        return text
    }

    /// A short, human-friendly line for the event list.
    var oneLineSummary: String {
        switch type {
        case "engine_start":
            return "engine started"
        case "engine_done":
            let s = status ?? "?"
            if let m = manuscriptPath {
                return "engine done (\(s)) — \(m)"
            }
            return "engine done (\(s))"
        case "pause_requested":
            return "pause requested"
        case "pause_acknowledged":
            return "paused at stage boundary"
        case "cancel_requested":
            return "cancel requested"
        case "stage_start":
            return "▶︎ \(stage ?? "?")"
        case "stage_end":
            let dur = durationSeconds.map { String(format: "%.1fs", $0) } ?? "?"
            return "✓ \(stage ?? "?") (\(dur))"
        case "file_created":
            return "created \(artifactPath ?? "")"
        case "file_modified":
            return "modified \(artifactPath ?? "")"
        case "input_queued":
            return "input queued"
        case "user_input_applied":
            return "user input applied"
        case "attachment_queued":
            return "attachment queued \(artifactPath ?? "")"
        case "attachment_summary_start":
            return "summarizing uploaded attachment(s)"
        case "attachment_summary_done":
            return "attachment summary ready"
        case "attachment_summary_failed":
            return "attachment summary issue: \(message ?? "")"
        case "claude_invocation":
            let preview = promptPreview ?? ""
            return "→ claude \(stage ?? "?"): \(preview.prefix(80))"
        case "claude_done":
            let cost = costUSD.map { String(format: "$%.4f", $0) } ?? "?"
            let dur = durationSeconds.map { String(format: "%.1fs", $0) } ?? "?"
            return "← claude \(stage ?? "?") (\(dur), \(cost))"
        case "qa_iteration":
            let r = round ?? 0
            let sc = score.map(String.init) ?? "?"
            let ff = fatalFlaws.map(String.init) ?? "?"
            return "QA round \(r): score=\(sc) fatal_flaws=\(ff)"
        case "info":
            return message ?? "info"
        case "error":
            return "ERROR \(stage ?? ""): \(message ?? "")"
        default:
            return "\(type) \(message ?? "")"
        }
    }

    static func decode(from line: String) -> EngineEvent? {
        guard let data = line.data(using: .utf8) else { return nil }
        guard let parsed = try? JSONDecoder().decode([String: AnyCodable].self, from: data) else {
            return nil
        }
        guard let type = parsed["type"]?.asString else { return nil }
        let ts = parsed["ts"]?.asString ?? ""
        var rest = parsed
        rest.removeValue(forKey: "type")
        rest.removeValue(forKey: "ts")
        return EngineEvent(type: type, ts: ts, data: rest)
    }

    private static func shortTimeFallback(_ ts: String) -> String {
        guard let tRange = ts.range(of: "T") else {
            return ts
        }
        let afterT = ts[tRange.upperBound...]
        if let dotRange = afterT.range(of: ".") {
            return String(afterT[..<dotRange.lowerBound])
        }
        if let zRange = afterT.range(of: "Z") {
            return String(afterT[..<zRange.lowerBound])
        }
        return String(ts.suffix(8))
    }
}

enum EventDisplayKind: Equatable {
    case stage
    case error(fatal: Bool)
    case control
    case artifact
    case userInput
    case normal

    static func classify(_ event: EngineEvent) -> EventDisplayKind {
        switch event.type {
        case "stage_start", "stage_end":
            return .stage
        case "error":
            return .error(fatal: event.fatal ?? false)
        case "pause_requested", "pause_acknowledged", "cancel_requested", "engine_done":
            if event.status == ThreadStatus.cancelled.rawValue {
                return .control
            }
            return event.type == "engine_done" ? .normal : .control
        case "file_created", "file_modified", "attachment_queued", "attachment_summary_done":
            return .artifact
        case "input_queued", "user_input_applied":
            return .userInput
        default:
            if !event.outputFiles.isEmpty || event.artifactPath != nil {
                return .artifact
            }
            return .normal
        }
    }
}

private extension JSONEncoder {
    static var prettySorted: JSONEncoder {
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
        return encoder
    }
}
