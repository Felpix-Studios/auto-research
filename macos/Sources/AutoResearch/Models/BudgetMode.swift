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
        case .fastAndDirty: return "Quick exploratory pass"
        case .caffeinatedPostDoc: return "Balanced rigor, standard run"
        case .tenureTrackProfessor: return "Exhaustive, publication-grade"
        }
    }

    /// Five-dimension structured summary used by BudgetPicker.
    var summary: BudgetSummary {
        switch self {
        case .fastAndDirty:
            return BudgetSummary(
                librarians: "2 librarians",
                qaRounds: "1 review-revise round",
                rigor: "Breadth over depth — skip optional fan-outs",
                wallTime: "~5–10 min",
                cost: "$0.50 – $2"
            )
        case .caffeinatedPostDoc:
            return BudgetSummary(
                librarians: "3 librarians",
                qaRounds: "2 review-revise rounds",
                rigor: "Thorough but practical — pursue obvious threads",
                wallTime: "~15–30 min",
                cost: "$5 – $15"
            )
        case .tenureTrackProfessor:
            return BudgetSummary(
                librarians: "5 librarians + citation chains",
                qaRounds: "3 review-revise rounds",
                rigor: "Exhaustive — every angle, every adversarial review",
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
