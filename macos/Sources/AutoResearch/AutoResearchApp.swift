import SwiftUI

@main
struct AutoResearchApp: App {
    @StateObject private var settings: AppSettings
    @StateObject private var threadStore: ThreadStore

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

        Settings {
            SettingsView()
                .environmentObject(settings)
        }
    }
}
