import Foundation

final class EngineProcess {
    private let workspaceURL: URL
    private let mode: BudgetMode
    private let pythonPath: String
    private let claudePath: String
    private let ingestModel: String
    private let reasoningModel: String
    private let pluginModel: String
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
        settings: AppSettings,
        resume: Bool = false,
        restart: Bool = false
    ) {
        self.workspaceURL = workspaceURL
        self.mode = mode
        self.pythonPath = settings.pythonPath
        self.claudePath = settings.claudePath
        self.ingestModel = settings.ingestModel.trimmingCharacters(in: .whitespacesAndNewlines)
        self.reasoningModel = settings.reasoningModel.trimmingCharacters(in: .whitespacesAndNewlines)
        self.pluginModel = settings.pluginModel.trimmingCharacters(in: .whitespacesAndNewlines)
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
            "--claude-bin", claudePath,
        ]
        if !ingestModel.isEmpty {
            arguments.append(contentsOf: ["--ingest-model", ingestModel])
        }
        if !reasoningModel.isEmpty {
            arguments.append(contentsOf: ["--reasoning-model", reasoningModel])
        }
        if !pluginModel.isEmpty {
            arguments.append(contentsOf: ["--plugin-model", pluginModel])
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
