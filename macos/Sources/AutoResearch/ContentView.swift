import SwiftUI

struct ContentView: View {
    @EnvironmentObject var store: ThreadStore
    @EnvironmentObject var settings: AppSettings

    @State private var selection: ResearchThread.ID? = nil
    @State private var showingNewThread: Bool = false

    var body: some View {
        NavigationSplitView {
            Sidebar(selection: $selection, showingNewThread: $showingNewThread)
        } detail: {
            if let id = selection, let thread = store.threads.first(where: { $0.id == id }) {
                ThreadDetail(thread: thread)
            } else {
                ContentUnavailableView(
                    "No Thread Selected",
                    systemImage: "doc.text.magnifyingglass",
                    description: Text("Pick a thread from the sidebar or create a new one.")
                )
            }
        }
        .sheet(isPresented: $showingNewThread) {
            NewThreadSheet(isPresented: $showingNewThread, onCreated: { thread in
                selection = thread.id
            })
        }
        .onAppear {
            store.updateSelection(selection)
        }
        .onChange(of: selection) { _, newValue in
            store.updateSelection(newValue)
        }
    }
}
