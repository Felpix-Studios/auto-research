import SwiftUI

struct ThreadDetail: View {
    @EnvironmentObject var settings: AppSettings
    @ObservedObject var thread: ResearchThread

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(alignment: .firstTextBaseline) {
                Text(thread.name).font(.title2).bold()
                Spacer()
                StatusIndicator(status: thread.status, diameter: 12)
                Text(thread.status.label).foregroundStyle(.secondary)
            }

            if let stage = thread.currentStage, thread.status == .running {
                Label("Stage: \(stage)", systemImage: "gearshape.2")
                    .foregroundStyle(.blue)
            }

            if let err = thread.error, thread.status == .failed {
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
                case .idle, .failed:
                    Button {
                        thread.start(settings: settings)
                    } label: {
                        Label("Start", systemImage: "play.fill")
                    }
                    .buttonStyle(.borderedProminent)
                case .running:
                    Button(role: .destructive) {
                        thread.cancel()
                    } label: {
                        Label("Cancel", systemImage: "stop.fill")
                    }
                case .done:
                    EmptyView()
                }

                if thread.status == .done, thread.manuscriptPath != nil {
                    Button {
                        thread.openManuscript()
                    } label: {
                        Label("Open Manuscript", systemImage: "doc.text")
                    }
                }

                Button {
                    thread.showInFinder()
                } label: {
                    Label("Show in Finder", systemImage: "folder")
                }

                Spacer()
            }

            GroupBox("Events") {
                EventListView(events: thread.events)
                    .frame(minHeight: 220, maxHeight: .infinity)
            }
        }
        .padding(16)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .navigationTitle(thread.name)
    }
}
