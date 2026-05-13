import SwiftUI

struct Sidebar: View {
    @EnvironmentObject var store: ThreadStore
    @EnvironmentObject var settings: AppSettings
    @Binding var selection: ResearchThread.ID?
    @Binding var showingNewThread: Bool

    @State private var confirmDelete: ResearchThread? = nil

    private var deleteBinding: Binding<Bool> {
        Binding(
            get: { confirmDelete != nil },
            set: { if !$0 { confirmDelete = nil } }
        )
    }

    var body: some View {
        List(selection: $selection) {
            ForEach(store.threads) { thread in
                Row(thread: thread)
                    .tag(Optional(thread.id))
                    .contextMenu {
                        Button("Show in Finder") { thread.showInFinder() }
                        if thread.status == .starting || thread.status == .running || thread.status == .pausing {
                            Button("Cancel") { thread.cancel(settings: settings) }
                        }
                        Divider()
                        Button("Delete...", role: .destructive) { confirmDelete = thread }
                    }
            }
        }
        .listStyle(.sidebar)
        .toolbar {
            ToolbarItem(placement: .primaryAction) {
                Button {
                    showingNewThread = true
                } label: {
                    Label("New Thread", systemImage: "plus")
                }
            }
        }
        .confirmationDialog(
            "Delete this thread?",
            isPresented: deleteBinding,
            presenting: confirmDelete
        ) { thread in
            Button("Move to Trash", role: .destructive) {
                store.deleteThread(thread)
                if selection == thread.id { selection = nil }
            }
        } message: { thread in
            Text("\u{2018}\(thread.name)\u{2019} will be moved to the Trash. You can restore it from there.")
        }
        .navigationTitle("Threads")
    }
}

fileprivate struct Row: View {
    @ObservedObject var thread: ResearchThread

    var body: some View {
        HStack {
            StatusIndicator(status: thread.status)
            VStack(alignment: .leading) {
                Text(thread.name).lineLimit(1)
                if let stage = thread.currentStage, thread.status == .starting || thread.status == .running || thread.status == .pausing {
                    Text(stage)
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                } else {
                    Text(thread.status.label)
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                }
            }
        }
    }
}
