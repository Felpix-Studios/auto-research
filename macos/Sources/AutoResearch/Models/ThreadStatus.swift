import SwiftUI

enum ThreadStatus: String, Codable, CaseIterable {
    case idle
    case running
    case pausing
    case paused
    case done
    case failed

    var color: Color {
        switch self {
        case .idle: return .secondary
        case .running: return .blue
        case .pausing: return .orange
        case .paused: return .yellow
        case .done: return .green
        case .failed: return .red
        }
    }

    var label: String {
        switch self {
        case .idle: return "Idle"
        case .running: return "Running"
        case .pausing: return "Pausing"
        case .paused: return "Paused"
        case .done: return "Done"
        case .failed: return "Failed"
        }
    }
}
