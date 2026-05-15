import SwiftUI

enum ThreadStatus: String, Codable, CaseIterable {
    case idle
    case starting
    case running
    case pausing
    case paused
    case cancelling
    case cancelled
    case interrupted
    case done
    case failed

    static let active: Set<ThreadStatus> = [.starting, .running, .pausing, .cancelling]

    var isActive: Bool {
        Self.active.contains(self)
    }

    var isTerminal: Bool {
        switch self {
        case .done, .failed, .cancelled, .interrupted:
            return true
        case .idle, .starting, .running, .pausing, .paused, .cancelling:
            return false
        }
    }

    var isResumeable: Bool {
        switch self {
        case .paused, .cancelled, .interrupted, .failed:
            return true
        case .idle, .starting, .running, .pausing, .cancelling, .done:
            return false
        }
    }

    var color: Color {
        switch self {
        case .idle: return .secondary
        case .starting: return .blue.opacity(0.7)
        case .running: return .blue
        case .pausing: return .orange
        case .paused: return .yellow
        case .cancelling: return .orange
        case .cancelled: return .orange
        case .interrupted: return .red.opacity(0.8)
        case .done: return .green
        case .failed: return .red
        }
    }

    var label: String {
        switch self {
        case .idle: return "Idle"
        case .starting: return "Starting"
        case .running: return "Running"
        case .pausing: return "Pausing"
        case .paused: return "Paused"
        case .cancelling: return "Cancelling"
        case .cancelled: return "Cancelled"
        case .interrupted: return "Interrupted"
        case .done: return "Done"
        case .failed: return "Failed"
        }
    }
}
