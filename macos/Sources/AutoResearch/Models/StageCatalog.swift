import Foundation

/// Metadata about a single canonical engine stage.
///
/// The Python orchestrator (`auto_research/orchestrator.py`) is the source of
/// truth for stage keys and ordering. Some stages were renamed during the
/// project's lifetime, and persisted state on disk (state.json /
/// events.jsonl) may still carry the legacy names. `aliases` lets the UI
/// recognize either name for the same logical stage.
struct StageInfo: Hashable, Identifiable {
    /// Canonical engine key (e.g. "data_finder").
    let key: String
    /// User-visible label (e.g. "Data Finder").
    let displayName: String
    /// Legacy names that should match this stage.
    let aliases: Set<String>
    /// True for analysis_loop and manuscript_review_loop — stages that run
    /// multiple bounded sub-rounds and emit per-round Claude call events.
    let isLoop: Bool
    /// Prefixes for sub-round Claude call stage names. Sub-rounds match
    /// `^<prefix>(_r\d+|_backtrack.*)?$`. Empty for non-loop stages.
    let loopInvocationPrefixes: [String]

    var id: String { key }

    /// True when `name` is either the canonical key or any known alias.
    func matches(_ name: String) -> Bool {
        name == key || aliases.contains(name)
    }
}

enum StageStatus: Equatable {
    case pending
    case running
    case completed
    case skipped
    case failed
}

/// Authoritative list of engine stages, in execution order.
///
/// Keep in lockstep with `STAGES` and `STAGE_ALIASES` in
/// `auto_research/orchestrator.py`.
enum StageCatalog {
    static let all: [StageInfo] = [
        StageInfo(
            key: "ingest",
            displayName: "Ingest",
            aliases: [],
            isLoop: false,
            loopInvocationPrefixes: []
        ),
        StageInfo(
            key: "topic_seed",
            displayName: "Find Topic",
            aliases: ["gap_finder"],
            isLoop: false,
            loopInvocationPrefixes: []
        ),
        StageInfo(
            key: "spec_seed",
            displayName: "Seed Spec",
            aliases: ["spec_writer"],
            isLoop: false,
            loopInvocationPrefixes: []
        ),
        StageInfo(
            key: "lit_review",
            displayName: "Lit Review",
            aliases: [],
            isLoop: false,
            loopInvocationPrefixes: []
        ),
        StageInfo(
            key: "research_design",
            displayName: "Research Design",
            aliases: [],
            isLoop: false,
            loopInvocationPrefixes: []
        ),
        StageInfo(
            key: "data_finder",
            displayName: "Data Finder",
            aliases: ["data_acquirer"],
            isLoop: false,
            loopInvocationPrefixes: []
        ),
        StageInfo(
            key: "data_resolver",
            displayName: "Data Access",
            aliases: ["data_access"],
            isLoop: false,
            loopInvocationPrefixes: []
        ),
        StageInfo(
            key: "analysis_loop",
            displayName: "Analysis Loop",
            aliases: ["analysis"],
            isLoop: true,
            loopInvocationPrefixes: ["analysis", "review_r", "review_py"]
        ),
        StageInfo(
            key: "draft",
            displayName: "Draft",
            aliases: [],
            isLoop: false,
            loopInvocationPrefixes: []
        ),
        StageInfo(
            key: "proofread_revise",
            displayName: "Proofread + Revise",
            aliases: [],
            isLoop: false,
            loopInvocationPrefixes: []
        ),
        StageInfo(
            key: "manuscript_review_loop",
            displayName: "Manuscript Review Loop",
            aliases: ["qa_loop"],
            isLoop: true,
            loopInvocationPrefixes: ["review_paper", "revise_paper", "quality_gate"]
        ),
        StageInfo(
            key: "final_polish",
            displayName: "Final Polish",
            aliases: ["polish", "render_pdf"],
            isLoop: false,
            loopInvocationPrefixes: []
        ),
        StageInfo(
            key: "report",
            displayName: "Report",
            aliases: [],
            isLoop: false,
            loopInvocationPrefixes: []
        ),
    ]

    /// Resolve the status of `stage` given the thread's current state.
    /// `currentStage` and entries of `stagesCompleted` may be either canonical
    /// keys or legacy alias names.
    static func status(
        for stage: StageInfo,
        currentStage: String?,
        stagesCompleted: [String]
    ) -> StageStatus {
        if let current = currentStage, stage.matches(current) {
            return .running
        }
        if stagesCompleted.contains(where: { stage.matches($0) }) {
            return .completed
        }
        return .pending
    }

    /// Find canonical info for any stage name (canonical or alias). nil if
    /// the name is not a known stage.
    static func info(for name: String) -> StageInfo? {
        all.first { $0.matches(name) }
    }

    /// Resolve noisy implementation sub-stages to the logical stage the user
    /// understands in activity feeds.
    static func activityInfo(for name: String) -> StageInfo? {
        if let direct = info(for: name) {
            return direct
        }
        switch name {
        case _ where name.hasPrefix("ingest:"):
            return info(for: "ingest")
        case "data_selection":
            return info(for: "data_finder")
        case "r_review_summary":
            return info(for: "analysis_loop")
        case "analysis_review_summary":
            return info(for: "analysis_loop")
        case "proofread_initial", "revise_proofread":
            return info(for: "proofread_revise")
        case "provider_docs_ipums":
            return info(for: "data_resolver")
        case "review_triage", "data_finder_backtrack":
            return info(for: "manuscript_review_loop")
        case "proofread_final", "revise_proofread_final", "validate_bib":
            return info(for: "final_polish")
        case _ where name.hasPrefix("final_polish_latex_compile"):
            return info(for: "final_polish")
        case _ where name.hasPrefix("final_polish_latex_repair"):
            return info(for: "final_polish")
        default:
            break
        }
        for stage in all where stage.isLoop {
            if stage.loopInvocationPrefixes.contains(where: { matchesLoopSubRound(name: name, prefix: $0) }) {
                return stage
            }
        }
        return nil
    }

    private static func matchesLoopSubRound(name: String, prefix: String) -> Bool {
        guard name.hasPrefix(prefix) else { return false }
        let suffix = String(name.dropFirst(prefix.count))
        if suffix.isEmpty { return true }
        if suffix.hasPrefix("_backtrack") { return true }
        if suffix.hasPrefix("_r"), suffix.count > 2 {
            let digits = suffix.dropFirst(2)
            return !digits.isEmpty && digits.allSatisfy(\.isNumber)
        }
        return false
    }

    static func displayName(forInvocation name: String?) -> String {
        guard let name, !name.isEmpty else { return "Unknown stage" }
        if let round = roundNumber(name, prefix: "analysis_backtrack_r") {
            return "Analysis backtrack round \(round)"
        }
        if let round = roundNumber(name, prefix: "analysis_r") {
            return "Analysis round \(round)"
        }
        if let round = roundNumber(name, prefix: "review_r_r") {
            return "R review round \(round)"
        }
        if let round = roundNumber(name, prefix: "review_py_r") {
            return "Python review round \(round)"
        }
        if let round = roundNumber(name, prefix: "review_paper_r") {
            return "Manuscript review round \(round)"
        }
        if let round = roundNumber(name, prefix: "revise_paper_r") {
            return "Revision round \(round)"
        }
        if let round = roundNumber(name, prefix: "quality_gate_r") {
            return "Quality gate round \(round)"
        }
        if name.hasPrefix("data_finder_backtrack") {
            return "Data finder backtrack"
        }
        if name.hasPrefix("final_polish_latex_compile") {
            return "LaTeX compile"
        }
        if let round = roundNumber(name, prefix: "final_polish_latex_repair_r") {
            return "LaTeX repair round \(round)"
        }
        switch name {
        case "data_selection":
            return "Data selection"
        case "validate_bib":
            return "Bibliography validation"
        case "render_pdf":
            return "PDF render"
        default:
            break
        }
        if let stage = activityInfo(for: name) {
            return stage.displayName
        }
        return name
            .replacingOccurrences(of: "_", with: " ")
            .split(separator: " ")
            .map { word in
                word.prefix(1).uppercased() + String(word.dropFirst())
            }
            .joined(separator: " ")
    }

    private static func roundNumber(_ name: String, prefix: String) -> Int? {
        guard name.hasPrefix(prefix) else { return nil }
        let suffix = name.dropFirst(prefix.count)
        guard !suffix.isEmpty, suffix.allSatisfy(\.isNumber) else { return nil }
        return Int(suffix)
    }
}
