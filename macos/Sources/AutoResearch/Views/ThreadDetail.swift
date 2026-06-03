import AppKit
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
        let _ = ViewRenderProbe.mark("ThreadDetail")
        VStack(spacing: 0) {
            header

            Divider()

            VSplitView {
                ScrollView {
                    topDetailContent
                        .frame(minWidth: 0, maxWidth: .infinity, alignment: .topLeading)
                        .padding(16)
                }
                .frame(minWidth: 0, maxWidth: .infinity)
                .frame(minHeight: 220, idealHeight: 320, maxHeight: 440)
                .clipped()

                eventsCard
                    .padding(16)
                    .frame(minWidth: 0, maxWidth: .infinity, minHeight: 220, maxHeight: .infinity)
                    .clipped()
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)

            Divider()

            ProjectInputBar(thread: thread)
                .frame(minWidth: 0, maxWidth: .infinity)
                .padding(12)
                .background(.bar)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .navigationTitle(thread.name)
        .sheet(item: credentialRequestBinding) { request in
            CredentialPromptView(request: request, thread: thread)
                .environmentObject(settings)
        }
    }

    private var credentialRequestBinding: Binding<CredentialRequest?> {
        Binding(
            get: {
                guard thread.status == .paused,
                      let request = thread.credentialRequest,
                      !CredentialStore.shared.has(request.provider)
                else {
                    return nil
                }
                return request
            },
            set: { value in
                thread.credentialRequest = value
            }
        )
    }

    private var topDetailContent: some View {
        VStack(alignment: .leading, spacing: 14) {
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
        }
    }

    // MARK: - Header

    private var header: some View {
        HStack(alignment: .center) {
            Text(thread.name)
                .font(.title2)
                .bold()
                .lineLimit(1)
                .truncationMode(.tail)
                .layoutPriority(1)
            Spacer(minLength: 8)
            headerControls
            Button {
                thread.showInFinder()
            } label: {
                Image(systemName: "folder")
                    .frame(width: 24, height: 24)
            }
            .buttonStyle(.borderless)
            .help("Show in Finder")
            StatusIndicator(status: thread.status, diameter: 12)
            Text(thread.status.label)
                .foregroundStyle(.secondary)
                .lineLimit(1)
        }
        .padding(.horizontal, 16)
        .frame(height: 52, alignment: .center)
        .simultaneousGesture(TapGesture(count: 2).onEnded {
            NSApp.keyWindow?.performZoom(nil)
        })
    }

    // MARK: - Run card

    private var runCard: some View {
        VStack(alignment: .leading, spacing: 14) {
            RunHeaderView(
                status: thread.status,
                currentStage: thread.currentStage,
                stagesCompleted: thread.stagesCompleted,
                events: thread.events,
                liveActivity: thread.liveActivity,
                runningElapsedSeconds: thread.liveActivity?.elapsedSeconds
            )

            metricsGrid

            HStack(spacing: 6) {
                Text("Effort: \(thread.budgetMode.displayName)")
                Text("·")
                Text("Provider: \(thread.providerMode.shortLabel)")
                Text("·")
                Text("Analysis: \(thread.analysisLanguage.displayName)")
                Text("·")
                Text("Stages run: \(thread.stagesCompleted.count)")
            }
            .font(.caption)
            .foregroundStyle(.secondary)

        }
        .padding(14)
        .frame(minWidth: 0, maxWidth: .infinity, alignment: .leading)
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
        FlowLayout(horizontalSpacing: 10, verticalSpacing: 10) {
            MetricTile(
                icon: "dollarsign.circle",
                label: "Cost",
                value: costValue,
                monospacedValue: true,
                helpText: thread.costForecast?.tooltipText
            )
            .frame(minWidth: 140, idealWidth: 160, maxWidth: 190, alignment: .leading)
            MetricTile(
                icon: "arrow.down.circle",
                label: "Tokens In",
                value: formatInt(thread.tokensIn),
                monospacedValue: true
            )
            .frame(minWidth: 140, idealWidth: 160, maxWidth: 190, alignment: .leading)
            MetricTile(
                icon: "arrow.up.circle",
                label: "Tokens Out",
                value: formatInt(thread.tokensOut),
                monospacedValue: true
            )
            .frame(minWidth: 140, idealWidth: 160, maxWidth: 190, alignment: .leading)
            MetricTile(
                icon: "target",
                label: "Quality Gate",
                value: thread.qualityGateScore.map { "\($0)/100" } ?? "—",
                monospacedValue: true,
                emphasis: qualityEmphasis
            )
            .frame(minWidth: 140, idealWidth: 160, maxWidth: 190, alignment: .leading)
            MetricTile(
                icon: "exclamationmark.triangle",
                label: "Fatal Flaws",
                value: thread.fatalFlawsCount.map(String.init) ?? "—",
                monospacedValue: true,
                emphasis: (thread.fatalFlawsCount ?? 0) > 0 ? .danger : .neutral
            )
            .frame(minWidth: 140, idealWidth: 160, maxWidth: 190, alignment: .leading)
            MetricTile(
                icon: "arrow.triangle.2.circlepath",
                label: "QA Rounds",
                value: "\(thread.qaRoundsRun)",
                monospacedValue: true
            )
            .frame(minWidth: 140, idealWidth: 160, maxWidth: 190, alignment: .leading)
        }
    }

    private var costValue: String {
        if let forecast = thread.costForecast {
            return forecast.valueText
        }
        let money = String(format: "$%.2f", thread.costUSD)
        if thread.costKind == "api_rate_estimate" {
            return "~\(money) API-rate"
        }
        return money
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

    // MARK: - Header controls

    private var headerControls: some View {
        HStack(spacing: 8) {
            primaryButton
            secondaryButton
        }
        .controlSize(.small)
        .fixedSize(horizontal: true, vertical: false)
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
                snapshot: thread.eventListSnapshot,
                workspaceURL: thread.workspaceURL,
                currentStage: thread.currentStage,
                detailLevel: eventDetailLevel
            )
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
        .frame(minWidth: 0, maxWidth: .infinity)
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
