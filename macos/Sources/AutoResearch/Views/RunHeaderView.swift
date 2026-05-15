import SwiftUI

struct RunHeaderView: View {
    let status: ThreadStatus
    let currentStage: String?
    let stagesCompleted: [String]
    let events: [EngineEvent]

    @State private var spin: Double = 0

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            heroLine
            progressBar
            StageTimelineView(
                status: status,
                currentStage: currentStage,
                stagesCompleted: stagesCompleted,
                events: events
            )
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
        if let stage = currentStage,
           let info = StageCatalog.info(for: stage),
           let idx = StageCatalog.all.firstIndex(where: { $0.key == info.key })
        {
            return "Stage \(idx + 1) / \(StageCatalog.all.count) · \(info.displayName)"
        }
        return status.label
    }

    private var subtitle: String {
        let done = stagesCompleted.count
        let total = StageCatalog.all.count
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
        let total = Double(StageCatalog.all.count)
        guard total > 0 else { return 0 }
        let raw = Double(stagesCompleted.count) / total
        return min(1.0, max(0.0, raw))
    }
}
