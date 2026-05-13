import SwiftUI

struct ThreadDetail: View {
    @EnvironmentObject var settings: AppSettings
    @ObservedObject var thread: ResearchThread
    @AppStorage("auto_research.verboseEvents") private var verboseEvents: Bool = false

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(alignment: .firstTextBaseline) {
                Text(thread.name).font(.title2).bold()
                Spacer()
                StatusIndicator(status: thread.status, diameter: 12)
                Text(thread.status.label).foregroundStyle(.secondary)
            }

            if let stage = thread.currentStage, thread.status == .starting || thread.status == .running || thread.status == .pausing {
                Label("Stage: \(stage)", systemImage: "gearshape.2")
                    .foregroundStyle(.blue)
            }

            if let err = thread.error, thread.status == .failed || thread.status == .interrupted {
                GroupBox("Error") {
                    Text(err)
                        .foregroundStyle(.red)
                        .textSelection(.enabled)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
            }

            GroupBox("Run") {
                VStack(spacing: 2) {
                    StatRow(label: "Budget Mode", value: thread.budgetMode.displayName)
                    StatRow(label: "Cost (so far)", value: String(format: "$%.4f", thread.costUSD), monospaced: true)
                    StatRow(label: "Tokens In", value: "\(thread.tokensIn)", monospaced: true)
                    StatRow(label: "Tokens Out", value: "\(thread.tokensOut)", monospaced: true)
                    if let score = thread.qualityGateScore {
                        StatRow(label: "Quality Gate", value: "\(score)/100", monospaced: true)
                    }
                    if let ff = thread.fatalFlawsCount {
                        StatRow(label: "Fatal Flaws", value: "\(ff)", monospaced: true)
                    }
                    StatRow(label: "QA Rounds", value: "\(thread.qaRoundsRun)", monospaced: true)
                    if !thread.stagesCompleted.isEmpty {
                        StatRow(label: "Completed", value: thread.stagesCompleted.joined(separator: ", "))
                    }
                }
            }

            HStack(spacing: 12) {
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
                        thread.restart(settings: settings)
                    } label: {
                        Label("Restart", systemImage: "arrow.clockwise")
                    }
                    .buttonStyle(.borderedProminent)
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

                Spacer()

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
                default:
                    EmptyView()
                }

                Button {
                    thread.showInFinder()
                } label: {
                    Label("Show in Finder", systemImage: "folder")
                }

                Spacer()
            }

            GroupBox("Events") {
                EventListView(
                    events: thread.events,
                    workspaceURL: thread.workspaceURL,
                    currentStage: thread.currentStage,
                    verboseEvents: verboseEvents
                )
                .frame(minHeight: 220, maxHeight: .infinity)
            }

            ProjectInputBar(thread: thread)
        }
        .padding(16)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .navigationTitle(thread.name)
    }
}
