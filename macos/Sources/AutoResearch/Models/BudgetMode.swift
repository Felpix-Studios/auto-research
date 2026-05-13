import Foundation

enum BudgetMode: String, CaseIterable, Identifiable, Codable {
    case fastAndDirty = "fast-and-dirty"
    case caffeinatedPostDoc = "caffeinated-post-doc"
    case tenureTrackProfessor = "tenure-track-professor"

    var id: String { rawValue }

    var displayName: String {
        switch self {
        case .fastAndDirty: return "Fast and Dirty"
        case .caffeinatedPostDoc: return "Caffeinated Post-Doc"
        case .tenureTrackProfessor: return "Tenure-Track Professor"
        }
    }

    var description: String {
        switch self {
        case .fastAndDirty:
            return "Cheapest, fastest pass. One QA round, two librarians."
        case .caffeinatedPostDoc:
            return "Standard run. Three librarians, two review-revise rounds."
        case .tenureTrackProfessor:
            return "Maximum effort. Five librarians, three review-revise rounds."
        }
    }

    var costHint: String {
        switch self {
        case .fastAndDirty: return "~$0.50–$2"
        case .caffeinatedPostDoc: return "~$5–$15"
        case .tenureTrackProfessor: return "~$30+"
        }
    }
}

enum ResearchField: String, CaseIterable, Identifiable, Codable {
    case econ
    case polisci

    var id: String { rawValue }

    var displayName: String {
        switch self {
        case .econ: return "Economics"
        case .polisci: return "Political Science"
        }
    }
}
