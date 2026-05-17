import AppKit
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
        let _ = ViewRenderProbe.mark("Sidebar")
        VStack(spacing: 0) {
            SidebarHeader(showingNewThread: $showingNewThread)
            Divider().opacity(0.6)

            ScrollView {
                LazyVStack(spacing: 2) {
                    ForEach(store.threads) { thread in
                        Button {
                            selection = thread.id
                        } label: {
                            Row(thread: thread, isSelected: selection == thread.id)
                        }
                        .buttonStyle(.plain)
                        .contextMenu {
                            Button("Show in Finder") { thread.showInFinder() }
                            if thread.status == .starting || thread.status == .running || thread.status == .pausing {
                                Button("Cancel") { thread.cancel(settings: settings) }
                            }
                            Divider()
                            Button("Delete...", role: .destructive) { confirmDelete = thread }
                        }
                    }

                    if store.threads.isEmpty {
                        Text("No threads")
                            .font(.callout)
                            .foregroundStyle(.secondary)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .padding(.horizontal, 12)
                            .padding(.vertical, 10)
                    }
                }
                .padding(.horizontal, 8)
                .padding(.vertical, 8)
                .frame(maxWidth: .infinity, alignment: .topLeading)
            }
            .scrollContentBackground(.hidden)
            .background(Color.clear)
        }
        .background(.bar)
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
    }
}

fileprivate struct SidebarHeader: View {
    @Binding var showingNewThread: Bool
    private let headerHeight: CGFloat = 52

    var body: some View {
        HStack(spacing: 10) {
            Text("AutoResearch")
                .font(.headline.weight(.semibold))
                .lineLimit(1)
                .frame(maxWidth: .infinity, alignment: .leading)

            Button {
                showingNewThread = true
            } label: {
                Image(systemName: "plus")
                    .font(.system(size: 13, weight: .semibold))
                    .frame(width: 24, height: 24)
            }
            .buttonStyle(.borderless)
            .help("New Thread")
        }
        .padding(.leading, 78)
        .padding(.trailing, 10)
        .frame(height: headerHeight, alignment: .center)
        .background(.bar)
        .simultaneousGesture(TapGesture(count: 2).onEnded {
            NSApp.keyWindow?.performZoom(nil)
        })
    }
}

fileprivate struct Row: View {
    @ObservedObject var thread: ResearchThread
    let isSelected: Bool

    var body: some View {
        HStack(spacing: 8) {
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
            Spacer(minLength: 0)
        }
        .padding(.horizontal, 8)
        .padding(.vertical, 7)
        .frame(maxWidth: .infinity, alignment: .leading)
        .contentShape(Rectangle())
        .background(
            RoundedRectangle(cornerRadius: 7)
                .fill(isSelected ? Color.accentColor.opacity(0.16) : Color.clear)
        )
        .overlay(
            RoundedRectangle(cornerRadius: 7)
                .stroke(isSelected ? Color.accentColor.opacity(0.22) : Color.clear, lineWidth: 1)
        )
    }
}
