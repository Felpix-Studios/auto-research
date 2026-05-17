import Foundation

enum ProviderMode: String, CaseIterable, Identifiable, Codable {
    case claudeCodeCLI = "claude_code_cli"
    case codexCLI = "codex_cli"
    case anthropicAPI = "anthropic_api"
    case openAIAPI = "openai_api"

    var id: String { rawValue }

    var displayName: String {
        switch self {
        case .claudeCodeCLI: return "Claude Code CLI"
        case .codexCLI: return "Codex CLI"
        case .anthropicAPI: return "Anthropic API"
        case .openAIAPI: return "OpenAI API"
        }
    }

    var shortLabel: String {
        switch self {
        case .claudeCodeCLI: return "Claude Code"
        case .codexCLI: return "Codex"
        case .anthropicAPI: return "Anthropic"
        case .openAIAPI: return "OpenAI"
        }
    }

    var credentialProvider: String? {
        switch self {
        case .anthropicAPI: return "anthropic"
        case .openAIAPI: return "openai"
        case .claudeCodeCLI, .codexCLI: return nil
        }
    }

    @MainActor
    func availability(settings: AppSettings) -> (enabled: Bool, reason: String?) {
        switch self {
        case .claudeCodeCLI:
            let ok = FileManager.default.isExecutableFile(atPath: settings.claudePath)
            return (ok, ok ? nil : "Claude binary is missing.")
        case .codexCLI:
            let binaryOK = FileManager.default.isExecutableFile(atPath: settings.codexPath)
            let pluginOK = settings.codexPluginSourceExists
            if !binaryOK { return (false, "Codex binary is missing.") }
            if !pluginOK { return (false, "Codex plugin source is missing.") }
            return (true, nil)
        case .anthropicAPI:
            let ok = CredentialStore.shared.has("anthropic")
            return (ok, ok ? nil : "Add an Anthropic API key in Settings.")
        case .openAIAPI:
            let ok = CredentialStore.shared.has("openai")
            return (ok, ok ? nil : "Add an OpenAI API key in Settings.")
        }
    }
}
