import Foundation

struct ThreadDiskState: Decodable, Equatable {
    let workspacePath: String?
    let budgetMode: BudgetMode?
    let providerMode: ProviderMode?
    let analysisLanguage: AnalysisLanguage?
    let status: ThreadStatus?
    let currentStage: String?
    let stagesCompleted: [String]?
    let costUSD: Double?
    let tokensIn: Int?
    let tokensOut: Int?
    let costKind: String?
    let billingMode: String?
    let apiRateEstimateUSD: Double?
    let providerReportedCostUSD: Double?
    let qaRoundsRun: Int?
    let qualityGateScore: Int?
    let fatalFlawsCount: Int?
    let startedAt: String?
    let finishedAt: String?
    let error: String?
    let pauseRequestedAt: String?
    let pausedAt: String?
    let resumeMarkdownPath: String?
    let userContextRevision: Int?
    let manuscriptPath: String?
    let manuscriptPdfPath: String?
    let gapTopic: String?

    enum CodingKeys: String, CodingKey {
        case workspacePath = "workspace_path"
        case budgetMode = "budget_mode"
        case providerMode = "provider_mode"
        case analysisLanguage = "analysis_language"
        case status
        case currentStage = "current_stage"
        case stagesCompleted = "stages_completed"
        case costUSD = "cost_usd"
        case tokensIn = "tokens_in"
        case tokensOut = "tokens_out"
        case costKind = "cost_kind"
        case billingMode = "billing_mode"
        case apiRateEstimateUSD = "api_rate_estimate_usd"
        case providerReportedCostUSD = "provider_reported_cost_usd"
        case qaRoundsRun = "qa_rounds_run"
        case qualityGateScore = "quality_gate_score"
        case fatalFlawsCount = "fatal_flaws_count"
        case startedAt = "started_at"
        case finishedAt = "finished_at"
        case error
        case pauseRequestedAt = "pause_requested_at"
        case pausedAt = "paused_at"
        case resumeMarkdownPath = "resume_markdown_path"
        case userContextRevision = "user_context_revision"
        case manuscriptPath = "manuscript_path"
        case manuscriptPdfPath = "manuscript_pdf_path"
        case gapTopic = "gap_topic"
    }

    static func load(from workspaceURL: URL) -> ThreadDiskState? {
        let url = workspaceURL.appendingPathComponent("state.json")
        guard let data = try? Data(contentsOf: url) else { return nil }
        return try? JSONDecoder().decode(ThreadDiskState.self, from: data)
    }
}
