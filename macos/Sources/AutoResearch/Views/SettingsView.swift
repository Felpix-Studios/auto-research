import AppKit
import SwiftUI

struct SettingsView: View {
    @EnvironmentObject var settings: AppSettings

    var body: some View {
        TabView {
            generalTab
            pathsTab
            defaultsTab
        }
        .frame(width: 560, height: 420)
        .padding(20)
    }

    private var generalTab: some View {
        Form {
            Section("Identity") {
                TextField("Default author", text: $settings.defaultAuthor)
                TextField("Default institution", text: $settings.defaultInstitution)
            }
        }
        .tabItem { Label("General", systemImage: "person") }
    }

    private var pathsTab: some View {
        Form {
            Section("Tool paths") {
                pathRow(
                    label: "claude binary",
                    text: $settings.claudePath,
                    helper: "Used to launch each plugin invocation."
                )
                pathRow(
                    label: "Python binary",
                    text: $settings.pythonPath,
                    helper: "Must have auto_research installed (pip install -e ...)."
                )
            }
            Section("Library") {
                pathRow(
                    label: "Library directory",
                    text: $settings.libraryDirectoryPath,
                    helper: "All research projects live here."
                )
                HStack {
                    Spacer()
                    Button("Reveal in Finder") { revealLibrary() }
                }
            }
        }
        .tabItem { Label("Paths", systemImage: "folder") }
    }

    private var defaultsTab: some View {
        Form {
            Section("Defaults for new threads") {
                Picker("Field", selection: $settings.defaultField) {
                    ForEach(ResearchField.allCases) { f in
                        Text(f.displayName).tag(f)
                    }
                }
                .pickerStyle(.segmented)

                Picker("Budget mode", selection: $settings.defaultBudgetMode) {
                    ForEach(BudgetMode.allCases) { m in
                        Text(m.displayName).tag(m)
                    }
                }
            }

            Section("Model overrides") {
                TextField("Ingest model", text: $settings.ingestModel)
                TextField("Reasoning model", text: $settings.reasoningModel)
                TextField("Plugin model", text: $settings.pluginModel)
                Text("Leave blank to use the engine default.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
        }
        .tabItem { Label("Defaults", systemImage: "slider.horizontal.3") }
    }

    @ViewBuilder
    private func pathRow(label: String, text: Binding<String>, helper: String) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(label).bold()
            HStack {
                TextField("", text: text)
                    .textFieldStyle(.roundedBorder)
                Button("Browse...") { browseFor(text) }
            }
            Text(helper)
                .font(.caption)
                .foregroundStyle(.secondary)
        }
    }

    private func browseFor(_ binding: Binding<String>) {
        let panel = NSOpenPanel()
        panel.allowsMultipleSelection = false
        panel.canChooseFiles = true
        panel.canChooseDirectories = true
        panel.resolvesAliases = true
        let existing = binding.wrappedValue
        if !existing.isEmpty {
            let expanded = (existing as NSString).expandingTildeInPath
            panel.directoryURL = URL(fileURLWithPath: expanded).deletingLastPathComponent()
        }
        if panel.runModal() == .OK, let url = panel.url {
            binding.wrappedValue = url.path
        }
    }

    private func revealLibrary() {
        try? settings.ensureLibraryDirectoryExists()
        NSWorkspace.shared.activateFileViewerSelecting([settings.libraryDirectoryURL])
    }
}
