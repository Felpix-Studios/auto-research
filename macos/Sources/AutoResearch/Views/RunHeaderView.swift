import SwiftUI

struct RunHeaderView: View {
    let status: ThreadStatus
    let currentStage: String?
    let stagesCompleted: [String]

    /// Source of truth: auto_research/orchestrator.py STAGES.
    /// Keep in sync if stage list changes.
    static let canonicalStages: [String] = [
        "ingest",
        "gap_finder",
        "data_acquirer",
        "spec_writer",
        "lit_review",
        "analysis",
        "draft",
        "qa_loop",
        "polish",
        "report",
    ]

    static func displayName(for stage: String) -> String {
        switch stage {
        case "ingest": return "Ingest"
        case "gap_finder": return "Find Gap"
        case "data_acquirer": return "Data"
        case "spec_writer": return "Spec"
        case "lit_review": return "Lit Review"
        case "analysis": return "Analysis"
        case "draft": return "Draft"
        case "qa_loop": return "QA Loop"
        case "polish": return "Polish"
        case "report": return "Report"
        default:
            return stage
                .split(separator: "_")
                .map { $0.prefix(1).uppercased() + $0.dropFirst() }
                .joined(separator: " ")
        }
    }

    @State private var spin: Double = 0

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            heroLine
            progressBar
            stageBreadcrumb
        }
    }

    // MARK: - Hero line

    private var heroLine: some View {
        HStack(alignment: .firstTextBaseline, spacing: 12) {
            heroIcon
                .alignmentGuide(.firstTextBaseline) { $0[VerticalAlignment.center] }

            VStack(alignment: .leading, spacing: 2) {
                Text(headlineTitle)
                    .font(.headline)
                Text(subtitle)
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
            Spacer(minLength: 0)
        }
    }

    @ViewBuilder
    private var heroIcon: some View {
        let symbol = iconSymbol
        let color = iconColor
        if isSpinning {
            Image(systemName: symbol)
                .font(.title2)
                .foregroundStyle(color)
                .rotationEffect(.degrees(spin))
                .onAppear {
                    withAnimation(.linear(duration: 2.4).repeatForever(autoreverses: false)) {
                        spin = 360
                    }
                }
        } else {
            Image(systemName: symbol)
                .font(.title2)
                .foregroundStyle(color)
        }
    }

    private var iconSymbol: String {
        switch status {
        case .idle: return "circle.dashed"
        case .starting, .running: return "gearshape.2.fill"
        case .pausing, .paused: return "pause.circle.fill"
        case .done: return "checkmark.seal.fill"
        case .failed: return "exclamationmark.triangle.fill"
        case .cancelling, .cancelled, .interrupted: return "xmark.circle.fill"
        }
    }

    private var iconColor: Color {
        switch status {
        case .idle: return .secondary
        case .starting, .running: return .accentColor
        case .pausing, .paused: return .orange
        case .done: return .green
        case .failed: return .red
        case .cancelling, .cancelled, .interrupted: return .orange
        }
    }

    private var isSpinning: Bool {
        status == .starting || status == .running
    }

    private var headlineTitle: String {
        if let stage = currentStage, let idx = Self.canonicalStages.firstIndex(of: stage) {
            return "Stage \(idx + 1) / \(Self.canonicalStages.count) · \(Self.displayName(for: stage))"
        }
        return status.label
    }

    private var subtitle: String {
        let done = stagesCompleted.count
        let total = Self.canonicalStages.count
        return "\(done) of \(total) stages complete"
    }

    // MARK: - Progress bar

    private var progressBar: some View {
        GeometryReader { geo in
            let progress = clampedProgress
            ZStack(alignment: .leading) {
                Capsule()
                    .fill(Color.secondary.opacity(0.15))
                Capsule()
                    .fill(Color.accentColor)
                    .frame(width: max(0, geo.size.width * progress))
            }
        }
        .frame(height: 4)
        .animation(.easeInOut(duration: 0.4), value: stagesCompleted.count)
    }

    private var clampedProgress: Double {
        let total = Double(Self.canonicalStages.count)
        guard total > 0 else { return 0 }
        let raw = Double(stagesCompleted.count) / total
        return min(1.0, max(0.0, raw))
    }

    // MARK: - Stage breadcrumb

    private var stageBreadcrumb: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 4) {
                ForEach(Self.canonicalStages, id: \.self) { stage in
                    chip(for: stage)
                }
            }
            .padding(.vertical, 2)
        }
    }

    private func chip(for stage: String) -> some View {
        let kind = chipKind(for: stage)
        return Text(Self.displayName(for: stage))
            .font(.caption2)
            .foregroundStyle(kind.foreground)
            .padding(.horizontal, 8)
            .padding(.vertical, 3)
            .background(
                Capsule().fill(kind.background)
            )
            .scaleEffect(kind == .current ? 1.05 : 1.0)
            .animation(.easeInOut(duration: 0.2), value: kind)
    }

    private enum ChipKind {
        case completed, current, upcoming

        var background: Color {
            switch self {
            case .completed: return Color.accentColor.opacity(0.18)
            case .current: return Color.accentColor
            case .upcoming: return Color.secondary.opacity(0.10)
            }
        }

        var foreground: Color {
            switch self {
            case .completed: return .accentColor
            case .current: return .white
            case .upcoming: return .secondary
            }
        }
    }

    private func chipKind(for stage: String) -> ChipKind {
        if stage == currentStage { return .current }
        if stagesCompleted.contains(stage) { return .completed }
        return .upcoming
    }
}
