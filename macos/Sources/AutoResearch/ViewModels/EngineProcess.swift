import Foundation

final class EngineProcess {
    private let workspaceURL: URL
    private let mode: BudgetMode
    private let providerMode: ProviderMode
    private let pythonPath: String
    private let claudePath: String
    private let codexPath: String
    private let pluginSourceMode: String
    private let installedPluginPath: String
    private let ingestModel: String
    private let reasoningModel: String
    private let pluginModel: String
    private let codexModel: String
    private let resume: Bool
    private let restart: Bool

    private let process = Process()
    private var stdoutHandle: FileHandle?
    private var stderrHandle: FileHandle?
    private var hasStarted = false
    private var hasTerminated = false

    var onTerminate: ((Int32) -> Void)?

    @MainActor
    init(
        workspaceURL: URL,
        mode: BudgetMode,
        providerMode: ProviderMode,
        settings: AppSettings,
        resume: Bool = false,
        restart: Bool = false
    ) {
        self.workspaceURL = workspaceURL
        self.mode = mode
        self.providerMode = providerMode
        self.pythonPath = settings.pythonPath
        self.claudePath = settings.claudePath
        self.codexPath = settings.codexPath
        self.pluginSourceMode = settings.pluginSourceMode
        self.installedPluginPath = settings.installedPluginURL.path
        switch providerMode {
        case .claudeCodeCLI:
            self.ingestModel = settings.ingestModel.trimmingCharacters(in: .whitespacesAndNewlines)
            self.reasoningModel = settings.reasoningModel.trimmingCharacters(in: .whitespacesAndNewlines)
            self.pluginModel = settings.pluginModel.trimmingCharacters(in: .whitespacesAndNewlines)
            self.codexModel = ""
        case .codexCLI:
            self.ingestModel = ""
            self.reasoningModel = ""
            self.pluginModel = ""
            self.codexModel = settings.codexModel.trimmingCharacters(in: .whitespacesAndNewlines)
        case .anthropicAPI:
            self.ingestModel = settings.anthropicIngestModel.trimmingCharacters(in: .whitespacesAndNewlines)
            self.reasoningModel = settings.anthropicReasoningModel.trimmingCharacters(in: .whitespacesAndNewlines)
            self.pluginModel = settings.anthropicPluginModel.trimmingCharacters(in: .whitespacesAndNewlines)
            self.codexModel = ""
        case .openAIAPI:
            self.ingestModel = settings.openAIIngestModel.trimmingCharacters(in: .whitespacesAndNewlines)
            self.reasoningModel = settings.openAIReasoningModel.trimmingCharacters(in: .whitespacesAndNewlines)
            self.pluginModel = settings.openAIPluginModel.trimmingCharacters(in: .whitespacesAndNewlines)
            self.codexModel = ""
        }
        self.resume = resume
        self.restart = restart
    }

    func start() throws {
        guard !hasStarted else { return }
        hasStarted = true

        process.executableURL = URL(fileURLWithPath: pythonPath)
        var arguments = [
            "-m", "auto_research.engine", "run",
            "--workspace", workspaceURL.path,
            "--mode", mode.rawValue,
            "--provider-mode", providerMode.rawValue,
            "--claude-bin", claudePath,
            "--codex-bin", codexPath,
            "--plugin-source-mode", pluginSourceMode,
        ]
        if pluginSourceMode == "installed" {
            arguments.append(contentsOf: ["--installed-plugin-path", installedPluginPath])
        }
        if !ingestModel.isEmpty {
            arguments.append(contentsOf: ["--ingest-model", ingestModel])
        }
        if !reasoningModel.isEmpty {
            arguments.append(contentsOf: ["--reasoning-model", reasoningModel])
        }
        if !pluginModel.isEmpty {
            arguments.append(contentsOf: ["--plugin-model", pluginModel])
        }
        if !codexModel.isEmpty {
            arguments.append(contentsOf: ["--codex-model", codexModel])
        }
        if resume {
            arguments.append("--resume")
        }
        if restart {
            arguments.append("--restart")
        }
        process.arguments = arguments
        process.currentDirectoryURL = workspaceURL
        var environment = ProcessInfo.processInfo.environment
        if let ipumsKey = CredentialStore.shared.get("ipums") {
            environment["IPUMS_API_KEY"] = ipumsKey
        }
        if providerMode == .anthropicAPI, let anthropicKey = CredentialStore.shared.get("anthropic") {
            environment["ANTHROPIC_API_KEY"] = anthropicKey
        }
        if providerMode == .openAIAPI || providerMode == .codexCLI,
           let openAIKey = CredentialStore.shared.get("openai") {
            environment["OPENAI_API_KEY"] = openAIKey
        }
        if let bundleURL = Bundle.main.resourceURL?
            .appendingPathComponent("BundledPlugins", isDirectory: true)
            .appendingPathComponent("social-science-research", isDirectory: true),
           FileManager.default.fileExists(atPath: bundleURL.appendingPathComponent(".claude-plugin/plugin.json").path) {
            environment["AUTO_RESEARCH_PLUGIN_BUNDLE_ROOT"] = bundleURL.path
        }
        process.environment = environment

        let controlURL = workspaceURL.appendingPathComponent("control", isDirectory: true)
        try FileManager.default.createDirectory(at: controlURL, withIntermediateDirectories: true)
        stdoutHandle = try Self.openAppendHandle(
            controlURL.appendingPathComponent("engine.stdout.log")
        )
        stderrHandle = try Self.openAppendHandle(
            controlURL.appendingPathComponent("engine.stderr.log")
        )
        process.standardOutput = stdoutHandle
        process.standardError = stderrHandle

        process.terminationHandler = { [weak self] proc in
            guard let self else { return }
            self.cleanupHandles()
            guard !self.hasTerminated else { return }
            self.hasTerminated = true
            self.onTerminate?(proc.terminationStatus)
        }

        try process.run()
    }

    func terminate() {
        guard hasStarted, process.isRunning else { return }
        process.terminate()
    }

    private func cleanupHandles() {
        try? stdoutHandle?.close()
        try? stderrHandle?.close()
        stdoutHandle = nil
        stderrHandle = nil
    }

    private static func openAppendHandle(_ url: URL) throws -> FileHandle {
        if !FileManager.default.fileExists(atPath: url.path) {
            FileManager.default.createFile(atPath: url.path, contents: nil)
        }
        let handle = try FileHandle(forWritingTo: url)
        try handle.seekToEnd()
        return handle
    }
}
