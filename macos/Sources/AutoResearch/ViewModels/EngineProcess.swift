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

    private let process = Process()
    private let stdoutPipe = Pipe()
    private let stderrPipe = Pipe()

    private let bufferQueue = DispatchQueue(label: "auto-research.engine-process.buffer")
    private var stdoutBuffer = ""
    private var stderrBuffer = ""

    private var hasStarted = false
    private var hasTerminated = false

    var onEvent: ((EngineEvent) -> Void)?
    var onTerminate: ((Int32) -> Void)?

    @MainActor
    init(workspaceURL: URL, mode: BudgetMode, settings: AppSettings, resume: Bool = false) {
        self.workspaceURL = workspaceURL
        self.mode = mode
        self.pythonPath = settings.pythonPath
        self.claudePath = settings.claudePath
        self.ingestModel = settings.ingestModel.trimmingCharacters(in: .whitespacesAndNewlines)
        self.reasoningModel = settings.reasoningModel.trimmingCharacters(in: .whitespacesAndNewlines)
        self.pluginModel = settings.pluginModel.trimmingCharacters(in: .whitespacesAndNewlines)
        self.resume = resume
    }

    var stderrTail: String {
        bufferQueue.sync { stderrBuffer }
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
        process.arguments = arguments
        process.currentDirectoryURL = workspaceURL
        process.standardOutput = stdoutPipe
        process.standardError = stderrPipe

        stdoutPipe.fileHandleForReading.readabilityHandler = { [weak self] handle in
            guard let self else { return }
            let data = handle.availableData
            if data.isEmpty { return }
            self.handleStdoutChunk(data)
        }

        stderrPipe.fileHandleForReading.readabilityHandler = { [weak self] handle in
            guard let self else { return }
            let data = handle.availableData
            if data.isEmpty { return }
            guard let chunk = String(data: data, encoding: .utf8) else { return }
            self.bufferQueue.async {
                self.stderrBuffer.append(chunk)
                if self.stderrBuffer.count > 64_000 {
                    let overflow = self.stderrBuffer.count - 64_000
                    self.stderrBuffer.removeFirst(overflow)
                }
            }
        }

        process.terminationHandler = { [weak self] proc in
            guard let self else { return }
            self.cleanupHandlers()
            self.flushStdoutOnExit()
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

    private func handleStdoutChunk(_ data: Data) {
        guard let chunk = String(data: data, encoding: .utf8) else { return }
        var completedLines: [String] = []
        bufferQueue.sync {
            stdoutBuffer.append(chunk)
            while let newlineRange = stdoutBuffer.range(of: "\n") {
                let line = String(stdoutBuffer[..<newlineRange.lowerBound])
                stdoutBuffer.removeSubrange(..<newlineRange.upperBound)
                completedLines.append(line)
            }
        }
        for line in completedLines {
            let trimmed = line.trimmingCharacters(in: .whitespacesAndNewlines)
            if trimmed.isEmpty { continue }
            if let event = EngineEvent.decode(from: trimmed) {
                onEvent?(event)
            }
        }
    }

    private func flushStdoutOnExit() {
        var leftover = ""
        bufferQueue.sync {
            leftover = stdoutBuffer
            stdoutBuffer = ""
        }
        let trimmed = leftover.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.isEmpty { return }
        if let event = EngineEvent.decode(from: trimmed) {
            onEvent?(event)
        }
    }

    private func cleanupHandlers() {
        stdoutPipe.fileHandleForReading.readabilityHandler = nil
        stderrPipe.fileHandleForReading.readabilityHandler = nil
    }
}
