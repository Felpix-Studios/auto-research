import AppKit
import SwiftUI

struct SettingsView: View {
    @EnvironmentObject var settings: AppSettings
    @State private var ipumsAPIKey: String = ""
    @State private var anthropicAPIKey: String = ""
    @State private var openAIAPIKey: String = ""
    @State private var credentialMessage: String? = nil
    @State private var credentialRevision: Int = 0

    var body: some View {
        TabView {
            generalTab
            pathsTab
            defaultsTab
            providersTab
            dataAccessTab
        }
        .frame(width: 640, height: 620)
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
                    label: "codex binary",
                    text: $settings.codexPath,
                    helper: "Used for Codex CLI provider mode."
                )
                pathRow(
                    label: "Python binary",
                    text: $settings.pythonPath,
                    helper: "Must have auto_research installed (pip install -e ...)."
                )
            }
            Section("Research Plugin") {
                Toggle("Use installed plugin if present", isOn: $settings.useInstalledPlugin)
                VStack(alignment: .leading, spacing: 4) {
                    pathRow(
                        label: "Installed plugin path",
                        text: $settings.installedPluginPath,
                        helper: "Optional development override for social-science-research."
                    )
                    .disabled(!settings.useInstalledPlugin)
                    Text(pluginStatusText)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .textSelection(.enabled)
                    if settings.useInstalledPlugin && !settings.installedPluginExists {
                        Text("Installed plugin missing; engine runs fall back to the bundled plugin.")
                            .font(.caption)
                            .foregroundStyle(.orange)
                    }
                }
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
                    ForEach(ResearchField.defaultCases) { f in
                        Text(f.displayName).tag(f)
                    }
                }
                .pickerStyle(.segmented)

                VStack(alignment: .leading, spacing: 8) {
                    Text("Default effort").bold()
                    BudgetPicker(
                        selection: $settings.defaultBudgetMode,
                        costEstimates: settings.budgetCostEstimates
                    )
                }
            }

            Section("Claude model overrides") {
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

    private var providersTab: some View {
        Form {
            Section("Provider Credentials") {
                credentialRow(
                    title: "Anthropic",
                    provider: "anthropic",
                    envVar: "ANTHROPIC_API_KEY",
                    secret: $anthropicAPIKey
                )
                credentialRow(
                    title: "OpenAI",
                    provider: "openai",
                    envVar: "OPENAI_API_KEY",
                    secret: $openAIAPIKey
                )
            }

            Section("Codex") {
                TextField("Codex model override", text: $settings.codexModel)
                Text("Leave blank to use Codex CLI configuration.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }

            Section("Anthropic API models") {
                TextField("Ingest model", text: $settings.anthropicIngestModel)
                TextField("Reasoning model", text: $settings.anthropicReasoningModel)
                TextField("Plugin model", text: $settings.anthropicPluginModel)
            }

            Section("OpenAI API models") {
                TextField("Ingest model", text: $settings.openAIIngestModel)
                TextField("Reasoning model", text: $settings.openAIReasoningModel)
                TextField("Plugin model", text: $settings.openAIPluginModel)
                Text("Leave blank to use gpt-5.5 with effort based on selected budget.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
        }
        .tabItem { Label("Providers", systemImage: "network") }
    }

    private var dataAccessTab: some View {
        Form {
            Section("IPUMS") {
                HStack {
                    Text("Status").bold()
                    Spacer()
                    Text(ipumsConfigured ? "Configured" : "Missing")
                        .foregroundStyle(ipumsConfigured ? .green : .secondary)
                }
                SecureField("IPUMS API Key", text: $ipumsAPIKey)
                    .textFieldStyle(.roundedBorder)
                HStack {
                    Button(ipumsConfigured ? "Replace" : "Set") {
                        saveCredential(provider: "ipums", secret: ipumsAPIKey)
                    }
                    .disabled(ipumsAPIKey.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                    Button("Delete") {
                        deleteCredential(provider: "ipums")
                    }
                    .disabled(!ipumsConfigured)
                    Button("Test") {
                        credentialMessage = ipumsConfigured ? "IPUMS key is configured." : "IPUMS key is missing."
                    }
                    Spacer()
                }
                Text("Stored in macOS Keychain and passed to engine runs as IPUMS_API_KEY.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                if let credentialMessage {
                    Text(credentialMessage)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .textSelection(.enabled)
                }
            }
        }
        .tabItem { Label("Data Access", systemImage: "key") }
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

    @ViewBuilder
    private func credentialRow(
        title: String,
        provider: String,
        envVar: String,
        secret: Binding<String>
    ) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Text(title).bold()
                Spacer()
                Text(CredentialStore.shared.has(provider) ? "Configured" : "Missing")
                    .foregroundStyle(CredentialStore.shared.has(provider) ? .green : .secondary)
            }
            SecureField("\(title) API Key", text: secret)
                .textFieldStyle(.roundedBorder)
            HStack {
                Button(CredentialStore.shared.has(provider) ? "Replace" : "Set") {
                    saveCredential(provider: provider, secret: secret.wrappedValue)
                }
                .disabled(secret.wrappedValue.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                Button("Delete") {
                    deleteCredential(provider: provider)
                }
                .disabled(!CredentialStore.shared.has(provider))
                Spacer()
            }
            Text("Stored in macOS Keychain and passed to engine runs as \(envVar).")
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

    private var ipumsConfigured: Bool {
        _ = credentialRevision
        return CredentialStore.shared.has("ipums")
    }

    private var pluginStatusText: String {
        let version = settings.bundledPluginVersion ?? "unknown"
        return "Bundled: Social Science Research \(version). Selected source: \(settings.selectedPluginSourceLabel). \(settings.bundledPluginStatus)."
    }

    private func saveCredential(provider: String, secret: String) {
        do {
            try CredentialStore.shared.set(secret.trimmingCharacters(in: .whitespacesAndNewlines), for: provider)
            if provider == "ipums" { ipumsAPIKey = "" }
            if provider == "anthropic" { anthropicAPIKey = "" }
            if provider == "openai" { openAIAPIKey = "" }
            credentialRevision += 1
            credentialMessage = "Credential saved."
        } catch {
            credentialMessage = error.localizedDescription
        }
    }

    private func deleteCredential(provider: String) {
        do {
            try CredentialStore.shared.delete(provider)
            credentialRevision += 1
            credentialMessage = "Credential deleted."
        } catch {
            credentialMessage = error.localizedDescription
        }
    }
}
