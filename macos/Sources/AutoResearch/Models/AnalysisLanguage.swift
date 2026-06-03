import Foundation

enum AnalysisLanguage: String, CaseIterable, Identifiable, Codable {
    case r = "r"
    case python = "python"

    var id: String { rawValue }

    var displayName: String {
        switch self {
        case .r: return "R"
        case .python: return "Python"
        }
    }

    var summary: String {
        switch self {
        case .r: return "tidyverse, fixest, ggplot2, review-r"
        case .python: return "pandas, statsmodels, matplotlib"
        }
    }

    init(from decoder: Decoder) throws {
        let container = try decoder.singleValueContainer()
        let raw = try container.decode(String.self).trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        switch raw {
        case "r":
            self = .r
        case "python", "py":
            self = .python
        default:
            self = .r
        }
    }
}
