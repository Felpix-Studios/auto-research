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
    var reasoningOutputTokens: Int? { data["reasoning_output_tokens"]?.asInt }
    var webSearchRequests: Int? { data["web_search_requests"]?.asInt }
    var costKind: String? { data["cost_kind"]?.asString }
    var billingMode: String? { data["billing_mode"]?.asString }
    var apiRateEstimateUSD: Double? { data["api_rate_estimate_usd"]?.asDouble }
    var providerReportedCostUSD: Double? { data["provider_reported_cost_usd"]?.asDouble }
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
    var nextBackoffSeconds: Double? { data["next_backoff_s"]?.asDouble ?? data["backoff_s"]?.asDouble }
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
    var providerLabel: String { data["provider_label"]?.asString ?? "Claude" }
    var exitCode: Int? { data["exit_code"]?.asInt }
    var timedOut: Bool? { data["timed_out"]?.asBool }
    var timeoutKind: String? { data["timeout_kind"]?.asString }
    var silentForSeconds: Double? { data["silent_for_s"]?.asDouble }
    var lastStreamAt: String? { data["last_stream_at"]?.asString }
    var lastToolName: String? { data["last_tool_name"]?.asString }
    var lastToolPreview: String? { data["last_tool_preview"]?.asString }
    var textEventsCount: Int? { data["text_events"]?.asInt }
    var subagentsCount: Int? { data["subagents"]?.asInt }
    var promptChars: Int? { data["prompt_chars"]?.asInt }
    var validationStatus: String? { data["validation_status"]?.asString }
    var issueCount: Int? { data["issue_count"]?.asInt }
    var sidecarType: String? { data["sidecar_type"]?.asString }
    var sidecarPath: String? { data["sidecar_path"]?.asString }
    var artifactSummaryPath: String? { data["summary_path"]?.asString }
    var projectedTotalUSDMid: Double? { data["projected_total_usd_mid"]?.asDouble }
    var projectedRemainingUSDMid: Double? { data["projected_remaining_usd_mid"]?.asDouble }
    var artifactPath: String? { data["path"]?.asString }
    var createdCount: Int? { data["created_count"]?.asInt }
    var modifiedCount: Int? { data["modified_count"]?.asInt }
    var totalCreatedCount: Int? { data["total_created_count"]?.asInt }
    var totalModifiedCount: Int? { data["total_modified_count"]?.asInt }
    var latestArtifactPath: String? { data["latest_path"]?.asString ?? artifactPath }
    var latestArtifactChange: String? { data["latest_change"]?.asString }
    var recoveryReason: String? {
        data["reason"]?.asString
            ?? data["degradation_reason"]?.asString
            ?? transientClass
            ?? message
    }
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
    var recentArtifactPaths: [String] {
        guard let raw = data["recent_files"]?.value as? [Any] else { return [] }
        return raw.compactMap { item in
            guard let dict = item as? [String: Any] else { return nil }
            return dict["path"] as? String
        }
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
             "artifact_activity", "artifact_summary",
             "error",
             "pause_requested", "pause_acknowledged", "cancel_requested",
             "qa_iteration",
             "analysis_exec_start", "analysis_exec_done",
             "analysis_review_unresolved", "analysis_unresolved",
             "sidecar_validated", "validation_warning", "stage_degraded",
             "stage_retrying", "stage_recovered", "artifact_salvaged",
             "checkpoint_reused", "plugin_prompt_warning",
             "credential_required",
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
            || type == "file_created"
            || type == "file_modified"
            || type == "files_changed"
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
        case "credential_required":
            let name = data["display_name"]?.asString ?? "credential"
            return "\(name) required"
        case "stage_start":
            return "Started \(stageDisplayName)"
        case "stage_end":
            let dur = durationSeconds.map { formatStageDuration($0) } ?? "?"
            return "Completed \(stageDisplayName) (\(dur))"
        case "artifact_activity":
            let created = createdCount ?? 0
            let modified = modifiedCount ?? 0
            var parts: [String] = []
            if created > 0 { parts.append("\(created) created") }
            if modified > 0 { parts.append("\(modified) modified") }
            if parts.isEmpty { parts.append("files changed") }
            if let latest = latestArtifactPath, !latest.isEmpty {
                return "Files updating: \(parts.joined(separator: ", ")) · latest \(latest)"
            }
            return "Files updating: \(parts.joined(separator: ", "))"
        case "artifact_summary":
            let created = createdCount ?? 0
            let modified = modifiedCount ?? 0
            var parts: [String] = []
            if created > 0 { parts.append("\(created) created") }
            if modified > 0 { parts.append("\(modified) modified") }
            if parts.isEmpty { parts.append("files changed") }
            if let latest = latestArtifactPath, !latest.isEmpty {
                return "Files written: \(parts.joined(separator: ", ")) · latest \(latest)"
            }
            return "Files written: \(parts.joined(separator: ", "))"
        case "file_created":
            return "File created: \(artifactPath ?? "")"
        case "file_modified":
            return "File updated: \(artifactPath ?? "")"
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
            return "\(providerLabel) \(stage ?? "?"): \(preview.prefix(80))"
        case "claude_call_started":
            let modelText = model.map { " · \($0)" } ?? ""
            return "\(providerLabel) attempt started: \(stageDisplayName)\(modelText)"
        case "claude_done", "claude_call_finished":
            let failed = (exitCode ?? 0) != 0 || timedOut == true || transientClass != nil
            let verb = timedOut == true ? "timed out" : (failed ? "failed" : "completed")
            if timedOut == true, let timeoutDetail = timeoutDetailText {
                return "\(providerLabel) attempt \(verb): \(stageDisplayName) (\(timeoutDetail), \(claudeAttemptFacts(failed: failed)))"
            }
            return "\(providerLabel) attempt \(verb): \(stageDisplayName) (\(claudeAttemptFacts(failed: failed)))"
        case "stage_retrying":
            let reason = recoveryReason ?? "stage issue"
            let backoff = nextBackoffSeconds.map { formatStageDuration($0) } ?? "soon"
            return "Retrying \(stageDisplayName) after \(reason) (next attempt in \(backoff))"
        case "stage_recovered":
            if recoveryReason == "review_report_missing_using_quality_gate" {
                return "Review report missing; using quality gate as fallback"
            }
            if recoveryReason == "revision_summary_recovered_from_manuscript_changes" {
                return "Recovered revision summary from manuscript changes"
            }
            return "Recovered \(stageDisplayName) from \(recoveryReason ?? "partial artifacts")"
        case "artifact_salvaged":
            return "Salvaged missing artifact: \(message ?? recoveryReason ?? "artifact recovered")"
        case "checkpoint_reused":
            return "Reused \(stageDisplayName) checkpoint/report"
        case "plugin_prompt_warning":
            return "Prompt warning: \(message ?? recoveryReason ?? "plugin prompt warning")"
        case "claude_retry":
            let kind = transientClass == "idle_timeout_local" ? "no CLI output" : (transientClass ?? "transient issue")
            let backoff = nextBackoffSeconds.map { formatStageDuration($0) } ?? "?"
            return "Retrying \(providerLabel) attempt for \(stageDisplayName) after \(kind) (\(backoff) backoff)"
        case "analysis_exec_start":
            return "Analysis execution started"
        case "analysis_exec_done":
            let dur = durationSeconds.map { formatStageDuration($0) } ?? "?"
            if timedOut == true {
                return "Analysis execution timed out (\(dur))"
            }
            if let exitCode, exitCode != 0 {
                return "Analysis execution failed with exit \(exitCode) (\(dur))"
            }
            return "Analysis execution completed (\(dur))"
        case "cost_forecast":
            let actual = formatCostLabel(costUSD, kind: costKind)
            let total = projectedTotalUSDMid.map { String(format: "~$%.2f", $0) } ?? "?"
            let remaining = projectedRemainingUSDMid.map { String(format: "~$%.2f", $0) } ?? "?"
            return "cost forecast \(actual) / \(total) (\(remaining) remaining)"
        case "claude_tool_call":
            let tool = toolName ?? "?"
            let preview = toolInputPreview.map { $0.isEmpty ? "" : " \($0)" } ?? ""
            return "\(tool)\(preview)"
        case "claude_tool_result":
            let tool = toolName ?? "?"
            return "\(tool) \(toolOk == false ? "failed" : "succeeded")"
        case "claude_subagent":
            let label = subagentLabel ?? "subagent"
            let preview = promptPreview ?? ""
            return "\(label): \(preview.prefix(80))"
        case "claude_progress":
            let el = elapsedSeconds.map { String(format: "%.0fs", $0) } ?? "?"
            let tc = toolCallsCount ?? 0
            return "\(stageDisplayName) (\(el), \(tc) tools)"
        case "claude_text":
            return excerpt ?? ""
        case "qa_iteration":
            let r = round ?? 0
            let sc = score.map(String.init) ?? "?"
            let ff = fatalFlaws.map(String.init) ?? "?"
            return "QA round \(r): score=\(sc) fatal_flaws=\(ff)"
        case "sidecar_validated":
            let status = validationStatus ?? "unchecked"
            let issues = issueCount ?? 0
            return "validated \(sidecarType ?? "sidecar") (\(status), \(issues) issues)"
        case "validation_warning":
            return "validation \(data["code"]?.asString ?? "warning"): \(message ?? "")"
        case "stage_degraded":
            if data["degradation_reason"]?.asString == "missing_revision_source" {
                return "Review repair source missing; continuing with caveat"
            }
            return "stage degraded: \(data["degradation_reason"]?.asString ?? message ?? "")"
        case "info":
            return message ?? "info"
        case "error":
            return "ERROR \(stage ?? ""): \(message ?? "")"
        default:
            return "\(type) \(message ?? "")"
        }
    }

    private var stageDisplayName: String {
        StageCatalog.displayName(forInvocation: stage)
    }

    private func claudeAttemptFacts(failed: Bool) -> String {
        let dur = durationSeconds.map { formatStageDuration($0) } ?? "?"
        let usage: String
        if failed, (costUSD ?? 0) <= 0 {
            usage = "usage unavailable"
        } else if (costUSD ?? 0) <= 0, ((tokensIn ?? 0) > 0 || (tokensOut ?? 0) > 0) {
            usage = "usage captured, cost unavailable"
        } else {
            usage = formatCostLabel(costUSD, kind: costKind, decimals: 4)
        }
        if let toolCalls = toolCallsCount, toolCalls > 0 {
            return "\(dur), \(usage), \(toolCalls) tools"
        }
        return "\(dur), \(usage)"
    }

    private var timeoutDetailText: String? {
        if timeoutKind == "idle_timeout_local", let silentForSeconds {
            return "no CLI output for \(formatTimeoutDuration(silentForSeconds))"
        }
        if timeoutKind == "wall_clock" {
            return "wall-clock limit reached"
        }
        if timeoutKind == "idle_timeout_api" {
            return "\(providerLabel) stream idle timeout"
        }
        return timeoutKind
    }

    private func formatTimeoutDuration(_ seconds: Double) -> String {
        if seconds >= 60, Int(seconds.rounded()) % 60 == 0 {
            return "\(Int(seconds.rounded()) / 60)m"
        }
        return formatStageDuration(seconds)
    }

    private func formatCostLabel(_ value: Double?, kind: String?, decimals: Int = 2) -> String {
        guard let value else { return "usage unavailable" }
        let money = String(format: "$%.\(decimals)f", value)
        if kind == "api_rate_estimate" {
            return "~\(money) API-rate"
        }
        return money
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
        case "stage_start", "stage_end", "stage_retrying", "stage_recovered",
             "checkpoint_reused", "plugin_prompt_warning":
            return .stage
        case "error":
            return .error(fatal: event.fatal ?? false)
        case "pause_requested", "pause_acknowledged", "cancel_requested", "credential_required", "engine_done":
            if event.status == ThreadStatus.cancelled.rawValue {
                return .control
            }
            return event.type == "engine_done" ? .normal : .control
        case "artifact_activity", "artifact_summary", "file_created", "file_modified", "attachment_queued",
             "attachment_summary_done", "artifact_salvaged", "sidecar_validated":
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
