import SwiftUI

@main
struct AutoResearchApp: App {
    @StateObject private var settings: AppSettings
    @StateObject private var threadStore: ThreadStore
    @AppStorage("auto_research.eventDetailLevel") private var eventDetailLevelRaw: String = EventDetailLevel.compact.rawValue

    init() {
        let s = AppSettings()
        _settings = StateObject(wrappedValue: s)
        _threadStore = StateObject(wrappedValue: ThreadStore(settings: s))
    }

    private var currentEventDetailLevel: EventDetailLevel {
        EventDetailLevel(rawValue: eventDetailLevelRaw) ?? .compact
    }

    var body: some Scene {
        WindowGroup {
            ContentView()
                .environmentObject(settings)
                .environmentObject(threadStore)
                .frame(minWidth: 900, minHeight: 600)
        }
        .windowStyle(.hiddenTitleBar)
        .commands {
            CommandMenu("Output") {
                Button("Cycle Event Detail (\(currentEventDetailLevel.label))") {
                    eventDetailLevelRaw = currentEventDetailLevel.next().rawValue
                }
                .keyboardShortcut("o", modifiers: [.control])

                Divider()

                ForEach(EventDetailLevel.allCases) { level in
                    Button(level.label) {
                        eventDetailLevelRaw = level.rawValue
                    }
                }
            }
        }

        Settings {
            SettingsView()
                .environmentObject(settings)
        }
    }
}
