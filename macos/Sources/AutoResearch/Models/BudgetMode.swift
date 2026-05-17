import Foundation

enum BudgetMode: String, CaseIterable, Identifiable, Codable {
    case fastAndDirty = "fast-and-dirty"
    case caffeinatedPostDoc = "caffeinated-post-doc"
    case tenureTrackProfessor = "tenure-track-professor"

    var id: String { rawValue }

    var displayName: String {
        switch self {
        case .fastAndDirty: return "Low"
        case .caffeinatedPostDoc: return "Medium"
        case .tenureTrackProfessor: return "High"
        }
    }

    /// One-line tagline shown under the title in pickers.
    var tagline: String {
        switch self {
        case .fastAndDirty: return "Focused lit review, shortest review loop"
        case .caffeinatedPostDoc: return "Working-paper run with deeper analysis and drafting"
        case .tenureTrackProfessor: return "Full research run with deeper reasoning throughout"
        }
    }

    /// Structured summary used by BudgetPicker.
    /// Static estimates mirror the seeded empirical full-run forecast in auto_research/costing.py.
    /// Live runs show actual + projected cost from control/cost_forecast.json after start.
    var summary: BudgetSummary {
        switch self {
        case .fastAndDirty:
            return BudgetSummary(
                librarians: "3 lit-review librarians",
                litReviewPlan: "Top journals, then backward/forward citation chains from ~3 anchor papers",
                qaRounds: "1 review-revise round",
                rigor: "Lean reasoning profile for all workflow calls",
                wallTime: "~5–10 min",
                cost: "~$12–$30"
            )
        case .caffeinatedPostDoc:
            return BudgetSummary(
                librarians: "4 lit-review librarians",
                litReviewPlan: "Top journals + NBER/SSRN/IZA, then backward/forward citation chains from ~5 anchor papers",
                qaRounds: "2 review-revise rounds",
                rigor: "Deeper reasoning for data analysis and drafting; standard profile elsewhere",
                wallTime: "~15–30 min",
                cost: "~$18–$50"
            )
        case .tenureTrackProfessor:
            return BudgetSummary(
                librarians: "5 lit-review librarians",
                litReviewPlan: "Top journals + NBER/SSRN/IZA + secondary/adjacent journals, then citation chains from ~7 anchor papers",
                qaRounds: "3 review-revise rounds",
                rigor: "Deeper reasoning profile for all workflow calls",
                wallTime: "~45–90 min",
                cost: "~$30–$85+"
            )
        }
    }
}

/// Structured budget summary so users can compare modes dimension-by-dimension.
struct BudgetSummary: Equatable {
    let librarians: String
    let litReviewPlan: String
    let qaRounds: String
    let rigor: String
    let wallTime: String
    let cost: String
}

enum ResearchField: String, CaseIterable, Identifiable, Codable {
    case econ
    case polisci
    case sociology
    case other

    var id: String { rawValue }

    static let defaultCases: [ResearchField] = [.econ, .polisci, .sociology]
    static let creationCases: [ResearchField] = [.econ, .polisci, .sociology, .other]

    var displayName: String {
        switch self {
        case .econ: return "Economics"
        case .polisci: return "Political Science"
        case .sociology: return "Sociology"
        case .other: return "Other"
        }
    }
}
