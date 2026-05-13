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
        case "stage_start":
            return "▶︎ \(stage ?? "?")"
        case "stage_end":
            let dur = durationSeconds.map { String(format: "%.1fs", $0) } ?? "?"
            return "✓ \(stage ?? "?") (\(dur))"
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
}
