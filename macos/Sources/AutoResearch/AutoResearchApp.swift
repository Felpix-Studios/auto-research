import SwiftUI

@main
struct AutoResearchApp: App {
    @StateObject private var settings: AppSettings
    @StateObject private var threadStore: ThreadStore
    @AppStorage("auto_research.verboseEvents") private var verboseEvents: Bool = false

    init() {
        let s = AppSettings()
        _settings = StateObject(wrappedValue: s)
        _threadStore = StateObject(wrappedValue: ThreadStore(settings: s))
    }

    var body: some Scene {
        WindowGroup {
            ContentView()
                .environmentObject(settings)
                .environmentObject(threadStore)
                .frame(minWidth: 900, minHeight: 600)
        }
        .commands {
            CommandMenu("Output") {
                Button(verboseEvents ? "Hide Verbose Events" : "Show Verbose Events") {
                    verboseEvents.toggle()
                }
                .keyboardShortcut("o", modifiers: [.control])
            }
        }

        Settings {
            SettingsView()
                .environmentObject(settings)
        }
    }
}
