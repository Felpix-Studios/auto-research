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
        case .fastAndDirty: return "Sonnet run, shortest review loop"
        case .caffeinatedPostDoc: return "Sonnet librarians, Opus drafting"
        case .tenureTrackProfessor: return "Opus run, longest review loop"
        }
    }

    /// Five-dimension structured summary used by BudgetPicker.
    var summary: BudgetSummary {
        switch self {
        case .fastAndDirty:
            return BudgetSummary(
                librarians: "2 librarians + citation chains",
                qaRounds: "2 review-revise rounds",
                rigor: "Sonnet 4.6 for all calls",
                wallTime: "~5–10 min",
                cost: "$0.50 – $2"
            )
        case .caffeinatedPostDoc:
            return BudgetSummary(
                librarians: "4 librarians + citation chains",
                qaRounds: "3 review-revise rounds",
                rigor: "Sonnet ingest/librarians, Opus elsewhere",
                wallTime: "~15–30 min",
                cost: "$5 – $15"
            )
        case .tenureTrackProfessor:
            return BudgetSummary(
                librarians: "5 librarians + citation chains",
                qaRounds: "4 review-revise rounds",
                rigor: "Opus 4.7 for all calls",
                wallTime: "~45–90 min",
                cost: "$30+"
            )
        }
    }
}

/// Structured budget summary so users can compare modes dimension-by-dimension.
struct BudgetSummary: Equatable {
    let librarians: String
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
