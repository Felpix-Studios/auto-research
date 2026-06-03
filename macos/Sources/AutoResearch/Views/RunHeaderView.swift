import SwiftUI

struct RunHeaderView: View {
    let status: ThreadStatus
    let currentStage: String?
    let stagesCompleted: [String]
    let events: [EngineEvent]
    let liveActivity: LiveActivityDisk?
    let runningElapsedSeconds: Double?

    var body: some View {
        let _ = ViewRenderProbe.mark("RunHeaderView")
        VStack(alignment: .leading, spacing: 12) {
            heroLine
            progressBar
            StageWindowView(
                status: status,
                currentStage: currentStage,
                stagesCompleted: stagesCompleted,
                events: events,
                fallbackStartedAt: liveActivity?.startedAtDate,
                runningElapsedSeconds: runningElapsedSeconds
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
        Image(systemName: symbol)
            .font(.title2)
            .foregroundStyle(color)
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

private struct StageWindowView: View {
    let status: ThreadStatus
    let currentStage: String?
    let stagesCompleted: [String]
    let events: [EngineEvent]
    let fallbackStartedAt: Date?
    let runningElapsedSeconds: Double?

    @State private var showingAllStages = false

    private var model: StageWindowModel {
        StageWindowModel.build(
            status: status,
            currentStage: currentStage,
            stagesCompleted: stagesCompleted,
            events: events,
            fallbackStartedAt: fallbackStartedAt,
            runningElapsedSeconds: runningElapsedSeconds
        )
    }

    var body: some View {
        ViewThatFits(in: .horizontal) {
            stageRow(items: model.visibleItems)
            stageRow(items: [("Current", model.current)])
        }
        .animation(.easeInOut(duration: 0.25), value: model.currentKey)
    }

    private func stageRow(items: [(label: String, item: StageWindowItem)]) -> some View {
        HStack(alignment: .top, spacing: 8) {
            ForEach(Array(items.enumerated()), id: \.element.item.id) { _, visible in
                StageWindowSegment(label: visible.label, item: visible.item)
                    .transition(.asymmetric(
                        insertion: .opacity.combined(with: .move(edge: .trailing)),
                        removal: .opacity.combined(with: .move(edge: .leading))
                    ))
            }

            Button {
                showingAllStages.toggle()
            } label: {
                Image(systemName: "list.bullet")
                    .frame(width: 24, height: 24)
            }
            .buttonStyle(.borderless)
            .help("Show all stages")
            .popover(isPresented: $showingAllStages, arrowEdge: .bottom) {
                StageTimelineView(
                    status: status,
                    currentStage: currentStage,
                    stagesCompleted: stagesCompleted,
                    events: events,
                    runningElapsedSeconds: runningElapsedSeconds
                )
                .padding(14)
                .frame(width: 340)
            }
        }
        .frame(minWidth: 0, maxWidth: .infinity, alignment: .leading)
    }
}

private struct StageWindowSegment: View {
    let label: String
    let item: StageWindowItem

    var body: some View {
        VStack(alignment: .leading, spacing: 5) {
            Text(label)
                .font(.caption2.weight(.medium))
                .foregroundStyle(.secondary)
                .lineLimit(1)

            HStack(alignment: .center, spacing: 7) {
                StageStatusIcon(status: item.status)
                    .frame(width: 16, height: 16)

                Text(item.title)
                    .font(.callout.weight(label == "Current" ? .semibold : .regular))
                    .foregroundStyle(titleColor)
                    .lineLimit(1)
                    .truncationMode(.tail)
                    .frame(minWidth: 0, maxWidth: .infinity, alignment: .leading)

                Spacer(minLength: 0)
            }

            trailingText
                .font(.caption2)
                .foregroundStyle(.secondary)
                .monospacedDigit()
                .lineLimit(1)
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 8)
        .frame(minWidth: 0, maxWidth: .infinity, alignment: .leading)
        .background(background)
        .overlay(
            RoundedRectangle(cornerRadius: 8)
                .stroke(borderColor, lineWidth: 1)
        )
        .clipShape(RoundedRectangle(cornerRadius: 8))
        .accessibilityElement(children: .combine)
    }

    @ViewBuilder
    private var trailingText: some View {
        switch item.status {
        case .running:
            StageElapsedLabel(elapsedSeconds: item.runningElapsedSeconds)
        case .completed:
            if let seconds = item.durationSeconds {
                Text(formatStageDuration(seconds))
            } else if item.isSynthetic {
                Text("done")
            } else {
                Text("completed")
            }
        case .failed:
            Text("failed")
                .foregroundStyle(.red)
        case .skipped:
            Text("skipped")
        case .pending:
            Text(item.isSynthetic ? "ready" : "pending")
        }
    }

    private var titleColor: Color {
        switch item.status {
        case .failed: return .red
        case .pending: return .secondary
        default: return .primary
        }
    }

    private var background: Color {
        label == "Current" ? Color.accentColor.opacity(0.07) : Color.secondary.opacity(0.045)
    }

    private var borderColor: Color {
        label == "Current" ? Color.accentColor.opacity(0.22) : Color.secondary.opacity(0.10)
    }
}

private struct StageElapsedLabel: View {
    let elapsedSeconds: Double?

    var body: some View {
        if let elapsedSeconds {
            Text("running \(formatStageDuration(max(0, elapsedSeconds)))")
                .foregroundStyle(Color.accentColor)
        } else {
            Text("running")
                .foregroundStyle(Color.accentColor)
        }
    }
}
