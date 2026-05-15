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

    /// Stage label, if any (e.g. "lit_review" on stage_start / stage_end / claude call events).
    var stage: String? { data["stage"]?.asString }
    var message: String? { data["message"]?.asString }
    var status: String? { data["status"]?.asString }
    var costUSD: Double? { data["cost_usd"]?.asDouble ?? data["actual_cost_usd"]?.asDouble }
    var tokensIn: Int? { data["tokens_in"]?.asInt }
    var tokensOut: Int? { data["tokens_out"]?.asInt }
    var durationSeconds: Double? { data["duration_s"]?.asDouble }
    var round: Int? { data["round"]?.asInt }
    var score: Int? { data["score"]?.asInt }
    var fatalFlaws: Int? { data["fatal_flaws"]?.asInt }
    var fatal: Bool? { data["fatal"]?.asBool }
    var errorClass: String? { data["error_class"]?.asString }
    var transientClass: String? { data["transient_class"]?.asString }
    var lastCompletedStage: String? { data["last_completed_stage"]?.asString }
    var suggestedAction: String? { data["suggested_action"]?.asString }
    var retryAttempt: Int? { data["attempt"]?.asInt }
    var backoffSeconds: Double? { data["backoff_s"]?.asDouble }
    var toolName: String? { data["tool_name"]?.asString }
    var toolInputPreview: String? { data["input_preview"]?.asString }
    var toolOk: Bool? { data["ok"]?.asBool }
    var subagentLabel: String? { data["subagent_label"]?.asString }
    var elapsedSeconds: Double? { data["elapsed_s"]?.asDouble }
    var toolCallsCount: Int? { data["tool_calls"]?.asInt }
    var textCharsCount: Int? { data["text_chars"]?.asInt }
    var excerpt: String? { data["excerpt"]?.asString }
    var manuscriptPath: String? { data["manuscript_path"]?.asString }
    var promptPreview: String? { data["prompt_preview"]?.asString }
    var model: String? { data["model"]?.asString }
    var exitCode: Int? { data["exit_code"]?.asInt }
    var textEventsCount: Int? { data["text_events"]?.asInt }
    var subagentsCount: Int? { data["subagents"]?.asInt }
    var projectedTotalUSDMid: Double? { data["projected_total_usd_mid"]?.asDouble }
    var projectedRemainingUSDMid: Double? { data["projected_remaining_usd_mid"]?.asDouble }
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
    var isMidCallNoise: Bool {
        switch type {
        case "claude_tool_call", "claude_tool_result", "claude_subagent",
             "claude_progress", "claude_text":
            return true
        default:
            return false
        }
    }
    var isCompactVisible: Bool {
        switch type {
        case "engine_start", "engine_done",
             "stage_start", "stage_end",
             "file_created", "file_modified", "files_changed",
             "error",
             "pause_requested", "pause_acknowledged", "cancel_requested",
             "qa_iteration",
             "analysis_exec_start", "analysis_exec_done",
             "analysis_review_unresolved", "analysis_unresolved",
             "cost_forecast",
             "claude_retry",
             "info":
            return true
        default:
            return false
        }
    }
    var isDetailedVisible: Bool {
        isCompactVisible
            || type == "claude_invocation"
            || type == "claude_done"
            || type == "claude_call_started"
            || type == "claude_call_finished"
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
        case "claude_call_started":
            let modelText = model.map { " · \($0)" } ?? ""
            return "→ claude \(stage ?? "?")\(modelText)"
        case "claude_done", "claude_call_finished":
            let cost = costUSD.map { String(format: "$%.4f", $0) } ?? "?"
            let dur = durationSeconds.map { String(format: "%.1fs", $0) } ?? "?"
            if let toolCalls = toolCallsCount, toolCalls > 0 {
                return "← claude \(stage ?? "?") (\(dur), \(cost), \(toolCalls) tools)"
            }
            return "← claude \(stage ?? "?") (\(dur), \(cost))"
        case "cost_forecast":
            let actual = costUSD.map { String(format: "$%.2f", $0) } ?? "$0.00"
            let total = projectedTotalUSDMid.map { String(format: "~$%.2f", $0) } ?? "?"
            let remaining = projectedRemainingUSDMid.map { String(format: "~$%.2f", $0) } ?? "?"
            return "cost forecast \(actual) / \(total) (\(remaining) remaining)"
        case "claude_retry":
            let kind = transientClass ?? "transient"
            let backoff = backoffSeconds.map { String(format: "%.0fs", $0) } ?? "?"
            return "↻ retrying \(stage ?? "?") (\(kind), backoff \(backoff))"
        case "claude_tool_call":
            let tool = toolName ?? "?"
            let preview = toolInputPreview.map { $0.isEmpty ? "" : " \($0)" } ?? ""
            return "  · \(tool)\(preview)"
        case "claude_tool_result":
            let tool = toolName ?? "?"
            return "  · \(tool) \(toolOk == false ? "✗" : "✓")"
        case "claude_subagent":
            let label = subagentLabel ?? "subagent"
            let preview = promptPreview ?? ""
            return "  ◌ \(label): \(preview.prefix(80))"
        case "claude_progress":
            let el = elapsedSeconds.map { String(format: "%.0fs", $0) } ?? "?"
            let tc = toolCallsCount ?? 0
            return "  … \(stage ?? "?") (\(el), \(tc) tools)"
        case "claude_text":
            return "  ✎ \(excerpt ?? "")"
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
    case midCall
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
        case "claude_tool_call", "claude_tool_result", "claude_subagent",
             "claude_progress", "claude_text":
            return .midCall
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
