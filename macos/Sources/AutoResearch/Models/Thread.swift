import AppKit
import Foundation
import SwiftUI

/// One research project. Wraps a workspace folder and exposes observable state for the UI.
/// The single source of truth is on disk: state.json + events.jsonl. The Thread mirrors them
/// into @Published properties so SwiftUI can render.
@MainActor
final class ResearchThread: ObservableObject, Identifiable {
    let id: UUID = UUID()
    let workspaceURL: URL

    @Published var name: String
    @Published var status: ThreadStatus = .idle
    @Published var budgetMode: BudgetMode = .caffeinatedPostDoc
    @Published var currentStage: String? = nil
    @Published var events: [EngineEvent] = []
    @Published var costUSD: Double = 0.0
    @Published var tokensIn: Int = 0
    @Published var tokensOut: Int = 0
    @Published var manuscriptPath: String? = nil
    @Published var error: String? = nil
    @Published var qualityGateScore: Int? = nil
    @Published var fatalFlawsCount: Int? = nil
    @Published var qaRoundsRun: Int = 0
    @Published var stagesCompleted: [String] = []
    @Published var startedAt: String? = nil
    @Published var finishedAt: String? = nil
    @Published var gapTopic: String? = nil
    @Published var pauseRequestedAt: String? = nil
    @Published var pausedAt: String? = nil
    @Published var resumeMarkdownPath: String? = nil
    @Published var userContextRevision: Int = 0

    private var engineProcess: EngineProcess? = nil

    /// Cap on retained events to keep memory bounded for long runs.
    private let maxRetainedEvents = 5_000

    init(workspaceURL: URL) {
        self.workspaceURL = workspaceURL
        self.name = workspaceURL.lastPathComponent
        loadStateFromDisk()
        loadEventsFromDisk()
    }

    // MARK: - Disk → memory

    /// Read state.json and update @Published properties. Tolerant of missing or partial files.
    func loadStateFromDisk() {
        let path = workspaceURL.appendingPathComponent("state.json")
        guard let data = try? Data(contentsOf: path),
              let dict = try? JSONDecoder().decode([String: AnyCodable].self, from: data)
        else { return }

        if let s = dict["status"]?.asString, let st = ThreadStatus(rawValue: s) {
            self.status = st
        }
        if let s = dict["budget_mode"]?.asString, let bm = BudgetMode(rawValue: s) {
            self.budgetMode = bm
        }
        self.currentStage = dict["current_stage"]?.asString
        self.costUSD = dict["cost_usd"]?.asDouble ?? 0.0
        self.tokensIn = dict["tokens_in"]?.asInt ?? 0
        self.tokensOut = dict["tokens_out"]?.asInt ?? 0
        self.manuscriptPath = dict["manuscript_path"]?.asString
        self.error = dict["error"]?.asString
        self.qualityGateScore = dict["quality_gate_score"]?.asInt
        self.fatalFlawsCount = dict["fatal_flaws_count"]?.asInt
        self.qaRoundsRun = dict["qa_rounds_run"]?.asInt ?? 0
        self.startedAt = dict["started_at"]?.asString
        self.finishedAt = dict["finished_at"]?.asString
        self.gapTopic = dict["gap_topic"]?.asString
        self.pauseRequestedAt = dict["pause_requested_at"]?.asString
        self.pausedAt = dict["paused_at"]?.asString
        self.resumeMarkdownPath = dict["resume_markdown_path"]?.asString
        self.userContextRevision = dict["user_context_revision"]?.asInt ?? 0
        if let raw = dict["stages_completed"]?.value as? [Any] {
            self.stagesCompleted = raw.compactMap { $0 as? String }
        }
    }

    /// Load events.jsonl entirely into memory. Called at cold start.
    func loadEventsFromDisk() {
        let path = workspaceURL.appendingPathComponent("events.jsonl")
        guard let text = try? String(contentsOf: path, encoding: .utf8) else { return }
        var loaded: [EngineEvent] = []
        for line in text.split(separator: "\n", omittingEmptySubsequences: true) {
            if let ev = EngineEvent.decode(from: String(line)) {
                loaded.append(ev)
            }
        }
        // Keep newest-first ordering for display.
        self.events = Array(loaded.reversed().prefix(maxRetainedEvents))
    }

    // MARK: - Engine control

    func start(settings: AppSettings) {
        startEngine(settings: settings, resume: false)
    }

    func resume(settings: AppSettings) {
        startEngine(settings: settings, resume: true)
    }

    private func startEngine(settings: AppSettings, resume: Bool) {
        guard engineProcess == nil else { return }
        // Reset relevant state for a fresh run.
        self.error = nil
        self.status = .running
        if !resume {
            self.startedAt = ISO8601DateFormatter().string(from: Date())
        }

        let proc = EngineProcess(
            workspaceURL: workspaceURL,
            mode: budgetMode,
            settings: settings,
            resume: resume
        )
        proc.onEvent = { [weak self] event in
            Task { @MainActor in
                self?.handleEvent(event)
            }
        }
        proc.onTerminate = { [weak self] exitCode in
            Task { @MainActor in
                self?.handleTermination(exitCode: exitCode)
            }
        }
        engineProcess = proc
        do {
            try proc.start()
        } catch {
            self.status = .failed
            self.error = "Failed to start engine: \(error.localizedDescription)"
            engineProcess = nil
        }
    }

    func cancel() {
        engineProcess?.terminate()
    }

    func requestPause(settings: AppSettings) {
        guard status == .running else { return }
        status = .pausing
        pauseRequestedAt = ISO8601DateFormatter().string(from: Date())
        let pythonPath = settings.pythonPath
        let workspace = workspaceURL.path
        Task {
            do {
                try await Self.runEngineCommand(
                    pythonPath: pythonPath,
                    arguments: [
                        "-m", "auto_research.engine", "pause",
                        "--workspace", workspace,
                    ]
                )
                await MainActor.run {
                    self.loadEventsFromDisk()
                }
            } catch {
                await MainActor.run {
                    self.status = .running
                    self.error = "Failed to request pause: \(error.localizedDescription)"
                }
            }
        }
    }

    func queueInput(message: String, attachments: [URL], settings: AppSettings) async throws {
        var arguments = [
            "-m", "auto_research.engine", "queue-input",
            "--workspace", workspaceURL.path,
            "--message", message,
        ]
        for attachment in attachments {
            arguments.append(contentsOf: ["--attachment", attachment.path])
        }
        try await Self.runEngineCommand(pythonPath: settings.pythonPath, arguments: arguments)
        loadEventsFromDisk()
    }

    /// Open the workspace in the macOS Finder, with the workspace folder selected.
    func showInFinder() {
        NSWorkspace.shared.activateFileViewerSelecting([workspaceURL])
    }

    /// Open the manuscript .tex/.qmd in the user's default app.
    func openManuscript() {
        guard let rel = manuscriptPath else { return }
        let abs = workspaceURL.appendingPathComponent(rel)
        NSWorkspace.shared.open(abs)
    }

    func openArtifact(relativePath: String, revealInFinder: Bool) {
        let url: URL
        if relativePath.hasPrefix("/") {
            url = URL(fileURLWithPath: relativePath)
        } else {
            url = workspaceURL.appendingPathComponent(relativePath)
        }
        if revealInFinder {
            NSWorkspace.shared.activateFileViewerSelecting([url])
        } else {
            NSWorkspace.shared.open(url)
        }
    }

    // MARK: - Event handling

    private func handleEvent(_ event: EngineEvent) {
        // Prepend newest-first
        events.insert(event, at: 0)
        if events.count > maxRetainedEvents {
            events = Array(events.prefix(maxRetainedEvents))
        }

        switch event.type {
        case "engine_start":
            status = .running
        case "engine_done":
            if let s = event.status, let st = ThreadStatus(rawValue: s) {
                status = st
            } else {
                status = .done
            }
            if let m = event.manuscriptPath { manuscriptPath = m }
        case "stage_start":
            currentStage = event.stage
            status = .running
        case "stage_end":
            if let s = event.stage, !stagesCompleted.contains(s) {
                stagesCompleted.append(s)
            }
        case "claude_done":
            if let c = event.costUSD { costUSD += c }
            if let i = event.tokensIn { tokensIn += i }
            if let o = event.tokensOut { tokensOut += o }
        case "qa_iteration":
            if let r = event.round { qaRoundsRun = r }
            if let s = event.score { qualityGateScore = s }
            if let f = event.fatalFlaws { fatalFlawsCount = f }
        case "error":
            if event.fatal == true {
                status = .failed
                error = event.message
            }
        case "pause_requested":
            status = .pausing
        case "pause_acknowledged":
            status = .paused
            currentStage = nil
            resumeMarkdownPath = event.data["resume_markdown_path"]?.asString
        case "user_input_applied":
            userContextRevision += 1
        default:
            break
        }
    }

    private func handleTermination(exitCode: Int32) {
        engineProcess = nil
        // Re-read state.json — the engine writes its final status before exiting.
        loadStateFromDisk()
        if status == .running || status == .pausing {
            status = exitCode == 0 ? .done : .failed
            if status == .failed, error == nil {
                error = "Engine exited \(exitCode)"
            }
        }
        finishedAt = ISO8601DateFormatter().string(from: Date())
    }

    deinit {
        // Note: deinit can't touch @Published or call MainActor methods, but it can
        // signal the child process to stop.
        engineProcess?.terminate()
    }

    nonisolated private static func runEngineCommand(
        pythonPath: String,
        arguments: [String]
    ) async throws {
        try await Task.detached(priority: .userInitiated) {
            let process = Process()
            process.executableURL = URL(fileURLWithPath: pythonPath)
            process.arguments = arguments
            let stderr = Pipe()
            process.standardError = stderr
            process.standardOutput = Pipe()
            try process.run()
            process.waitUntilExit()
            if process.terminationStatus != 0 {
                let data = stderr.fileHandleForReading.readDataToEndOfFile()
                let text = String(data: data, encoding: .utf8) ?? ""
                throw NSError(
                    domain: "AutoResearch",
                    code: Int(process.terminationStatus),
                    userInfo: [
                        NSLocalizedDescriptionKey: text.isEmpty
                            ? "engine command exited \(process.terminationStatus)"
                            : text
                    ]
                )
            }
        }.value
    }
}
