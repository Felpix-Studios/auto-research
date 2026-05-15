import SwiftUI

struct ThreadDetail: View {
    @EnvironmentObject var settings: AppSettings
    @ObservedObject var thread: ResearchThread
    @AppStorage("auto_research.eventDetailLevel") private var eventDetailLevelRaw: String = EventDetailLevel.compact.rawValue

    private var eventDetailLevel: Binding<EventDetailLevel> {
        Binding(
            get: { EventDetailLevel(rawValue: eventDetailLevelRaw) ?? .compact },
            set: { eventDetailLevelRaw = $0.rawValue }
        )
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            header

            if let err = thread.error, thread.status == .failed || thread.status == .interrupted {
                GroupBox("Error") {
                    Text(err)
                        .foregroundStyle(.red)
                        .textSelection(.enabled)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
            }

            runCard

            LiveActivityCard(
                events: thread.events,
                liveActivity: thread.liveActivity,
                currentStage: thread.currentStage,
                status: thread.status,
                workspaceURL: thread.workspaceURL
            )

            controlBar

            eventsCard

            ProjectInputBar(thread: thread)
        }
        .padding(16)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .navigationTitle(thread.name)
    }

    // MARK: - Header

    private var header: some View {
        HStack(alignment: .firstTextBaseline) {
            Text(thread.name).font(.title2).bold()
            Spacer()
            StatusIndicator(status: thread.status, diameter: 12)
            Text(thread.status.label).foregroundStyle(.secondary)
        }
    }

    // MARK: - Run card

    private var runCard: some View {
        VStack(alignment: .leading, spacing: 14) {
            RunHeaderView(
                status: thread.status,
                currentStage: thread.currentStage,
                stagesCompleted: thread.stagesCompleted,
                events: thread.events
            )

            metricsGrid

            HStack(spacing: 6) {
                Text("Mode: \(thread.budgetMode.displayName)")
                Text("·")
                Text("Stages run: \(thread.stagesCompleted.count)")
            }
            .font(.caption)
            .foregroundStyle(.secondary)

            if let caption = thread.costForecast?.modelMixCaption, !caption.isEmpty {
                Text("Model mix: \(caption)")
                    .font(.caption2)
                    .foregroundStyle(.secondary)
            }
        }
        .padding(14)
        .background(
            RoundedRectangle(cornerRadius: 12)
                .fill(Color.secondary.opacity(0.06))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 12)
                .stroke(Color.secondary.opacity(0.15), lineWidth: 1)
        )
    }

    private var metricsGrid: some View {
        LazyVGrid(columns: [GridItem(.adaptive(minimum: 140), spacing: 10)], spacing: 10) {
            MetricTile(
                icon: "dollarsign.circle",
                label: "Cost",
                value: costValue,
                subtitle: thread.costForecast?.remainingText,
                monospacedValue: true,
                helpText: thread.costForecast?.tooltipText
            )
            MetricTile(
                icon: "arrow.down.circle",
                label: "Tokens In",
                value: formatInt(thread.tokensIn),
                monospacedValue: true
            )
            MetricTile(
                icon: "arrow.up.circle",
                label: "Tokens Out",
                value: formatInt(thread.tokensOut),
                monospacedValue: true
            )
            MetricTile(
                icon: "target",
                label: "Quality Gate",
                value: thread.qualityGateScore.map { "\($0)/100" } ?? "—",
                monospacedValue: true,
                emphasis: qualityEmphasis
            )
            MetricTile(
                icon: "exclamationmark.triangle",
                label: "Fatal Flaws",
                value: thread.fatalFlawsCount.map(String.init) ?? "—",
                monospacedValue: true,
                emphasis: (thread.fatalFlawsCount ?? 0) > 0 ? .danger : .neutral
            )
            MetricTile(
                icon: "arrow.triangle.2.circlepath",
                label: "QA Rounds",
                value: "\(thread.qaRoundsRun)",
                monospacedValue: true
            )
        }
    }

    private var costValue: String {
        if let forecast = thread.costForecast {
            return forecast.valueText
        }
        return String(format: "$%.4f", thread.costUSD)
    }

    private var qualityEmphasis: MetricTileEmphasis {
        guard let score = thread.qualityGateScore else { return .neutral }
        if score >= 90 { return .success }
        if score >= 70 { return .neutral }
        return .warning
    }

    private func formatInt(_ value: Int) -> String {
        let formatter = NumberFormatter()
        formatter.numberStyle = .decimal
        return formatter.string(from: NSNumber(value: value)) ?? "\(value)"
    }

    // MARK: - Control bar

    private var controlBar: some View {
        HStack(spacing: 12) {
            primaryButton

            Spacer()

            secondaryButton

            Button {
                thread.showInFinder()
            } label: {
                Label("Show in Finder", systemImage: "folder")
            }

            Spacer()
        }
    }

    @ViewBuilder
    private var primaryButton: some View {
        switch thread.status {
        case .idle:
            Button {
                thread.start(settings: settings)
            } label: {
                Label("Start", systemImage: "play.fill")
            }
            .buttonStyle(.borderedProminent)
        case .starting, .running:
            Button {
                thread.requestPause(settings: settings)
            } label: {
                Label("Pause", systemImage: "pause.fill")
            }
        case .pausing:
            Button {
            } label: {
                Label("Pausing after current stage", systemImage: "pause.fill")
            }
            .disabled(true)
        case .paused, .cancelled, .interrupted:
            Button {
                thread.resume(settings: settings)
            } label: {
                Label("Resume", systemImage: "play.fill")
            }
            .buttonStyle(.borderedProminent)
        case .cancelling:
            EmptyView()
        case .failed:
            Button {
                thread.resume(settings: settings)
            } label: {
                if let stage = thread.stagesCompleted.last {
                    Label("Resume from \(stage)", systemImage: "play.fill")
                } else {
                    Label("Resume", systemImage: "play.fill")
                }
            }
            .buttonStyle(.borderedProminent)
            .disabled(thread.lastSuggestedAction == "fix_permissions")
            .help(
                thread.lastSuggestedAction == "fix_permissions"
                    ? "Workspace permissions need to be fixed before resuming"
                    : "Re-run from the most recent completed stage"
            )
        case .done:
            if thread.manuscriptPath != nil {
                Button {
                    thread.openManuscript()
                } label: {
                    Label("Open Manuscript", systemImage: "doc.text")
                }
                .buttonStyle(.borderedProminent)
            }
        }
    }

    @ViewBuilder
    private var secondaryButton: some View {
        switch thread.status {
        case .starting, .running, .pausing:
            Button(role: .destructive) {
                thread.cancel(settings: settings)
            } label: {
                Label("Cancel", systemImage: "stop.fill")
            }
        case .cancelling:
            Button(role: .destructive) {
            } label: {
                Label("Cancelling", systemImage: "stop.fill")
            }
            .disabled(true)
        case .failed:
            Button {
                thread.restart(settings: settings)
            } label: {
                Label("Restart from scratch", systemImage: "arrow.clockwise")
            }
        default:
            EmptyView()
        }
    }

    // MARK: - Events card

    private var eventsCard: some View {
        VStack(alignment: .leading, spacing: 0) {
            Text("Events")
                .font(.headline)
                .padding(.horizontal, 12)
                .padding(.top, 10)

            EventListView(
                events: thread.events,
                workspaceURL: thread.workspaceURL,
                currentStage: thread.currentStage,
                detailLevel: eventDetailLevel
            )
            .frame(minHeight: 240, maxHeight: .infinity)
        }
        .background(
            RoundedRectangle(cornerRadius: 12)
                .fill(Color.secondary.opacity(0.04))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 12)
                .stroke(Color.secondary.opacity(0.15), lineWidth: 1)
        )
    }
}
