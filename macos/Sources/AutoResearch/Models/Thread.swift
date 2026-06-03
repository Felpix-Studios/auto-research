import AppKit
import Foundation
import SwiftUI

/// One research project. The durable source of truth is on disk:
/// state.json + events.jsonl, with control/runtime.json as the live process binding.
@MainActor
final class ResearchThread: ObservableObject, Identifiable {
    let id: String
    let workspaceURL: URL

    @Published var name: String
    @Published var status: ThreadStatus = .idle
    @Published var budgetMode: BudgetMode = .caffeinatedPostDoc
    @Published var providerMode: ProviderMode = .claudeCodeCLI
    @Published var analysisLanguage: AnalysisLanguage = .r
    @Published var currentStage: String? = nil
    @Published var events: [EngineEvent] = []
    @Published var costUSD: Double = 0.0
    @Published var costKind: String = "unavailable"
    @Published var billingMode: String = "unknown"
    @Published var tokensIn: Int = 0
    @Published var tokensOut: Int = 0
    @Published var manuscriptPath: String? = nil
    @Published var manuscriptPdfPath: String? = nil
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
    @Published var lastSuggestedAction: String? = nil
    @Published var lastErrorClass: String? = nil
    @Published var costForecast: CostForecastDisk? = nil
    @Published var liveActivity: LiveActivityDisk? = nil
    @Published var liveArtifacts: LiveArtifactDisk? = nil
    @Published var eventListSnapshot: EventListSnapshot = .empty
    @Published var credentialRequest: CredentialRequest? = nil
    @Published var rawEventCount: Int = 0
    @Published var compactEventCount: Int = 0

    private var engineProcess: EngineProcess? = nil
    private var eventsByteOffset: UInt64 = 0
    private let maxRetainedEvents = 5_000

    init(workspaceURL: URL) {
        let standardized = workspaceURL.standardizedFileURL
        self.workspaceURL = standardized
        self.id = standardized.path
        self.name = standardized.lastPathComponent
        refreshFromDisk(reloadEvents: true)
    }

    var sortDate: Date {
        if let startedAt,
           let date = ISO8601DateFormatter.autoResearch.date(fromAutoResearch: startedAt)
        {
            return date
        }
        if let values = try? workspaceURL.resourceValues(forKeys: [
            .creationDateKey,
            .contentModificationDateKey,
        ]) {
            return values.creationDate ?? values.contentModificationDate ?? .distantPast
        }
        return .distantPast
    }

    // MARK: - Disk -> memory

    func refreshFromDisk(reloadEvents: Bool = false) {
        if reloadEvents {
            events = []
            eventsByteOffset = 0
            assignIfChanged(\.rawEventCount, 0)
            assignIfChanged(\.compactEventCount, 0)
        }
        let diskState = ThreadDiskState.load(from: workspaceURL)
        let runtime = RuntimeRecord.load(from: workspaceURL)
        apply(diskState: diskState, runtime: runtime)
        tailEventsFromDisk()
        readSidecarsFromDisk()
        refreshEventCounts()
        rebuildEventListSnapshot()
        applyEventAggregatesWhenStateTotalsAreMissing(diskState)
    }

    func loadStateFromDisk() {
        refreshFromDisk(reloadEvents: false)
    }

    func loadEventsFromDisk() {
        refreshFromDisk(reloadEvents: true)
    }

    private func apply(diskState: ThreadDiskState?, runtime: RuntimeRecord?) {
        guard let diskState else { return }

        let diskStatus = diskState.status ?? .idle
        let effective = RuntimeRecord.effectiveStatus(diskStatus: diskStatus, runtime: runtime)
        assignIfChanged(\.status, effective)

        if let bm = diskState.budgetMode {
            assignIfChanged(\.budgetMode, bm)
        }
        assignIfChanged(\.providerMode, diskState.providerMode ?? .claudeCodeCLI)
        assignIfChanged(\.analysisLanguage, diskState.analysisLanguage ?? .r)
        let fallbackStage = runtime?.isLive() == true ? runtime?.activeStage : nil
        assignIfChanged(\.currentStage, effective == .interrupted ? nil : (diskState.currentStage ?? fallbackStage))
        assignIfChanged(\.costUSD, diskState.costUSD ?? 0.0)
        assignIfChanged(\.costKind, diskState.costKind ?? "unavailable")
        assignIfChanged(\.billingMode, diskState.billingMode ?? "unknown")
        assignIfChanged(\.tokensIn, diskState.tokensIn ?? 0)
        assignIfChanged(\.tokensOut, diskState.tokensOut ?? 0)
        assignIfChanged(\.manuscriptPath, diskState.manuscriptPath)
        assignIfChanged(\.manuscriptPdfPath, diskState.manuscriptPdfPath)
        assignIfChanged(\.error, diskState.error)
        assignIfChanged(\.qualityGateScore, diskState.qualityGateScore)
        assignIfChanged(\.fatalFlawsCount, diskState.fatalFlawsCount)
        assignIfChanged(\.qaRoundsRun, diskState.qaRoundsRun ?? 0)
        assignIfChanged(\.startedAt, diskState.startedAt)
        assignIfChanged(\.finishedAt, diskState.finishedAt)
        assignIfChanged(\.gapTopic, diskState.gapTopic)
        assignIfChanged(\.pauseRequestedAt, diskState.pauseRequestedAt)
        assignIfChanged(\.pausedAt, diskState.pausedAt)
        assignIfChanged(\.resumeMarkdownPath, diskState.resumeMarkdownPath)
        assignIfChanged(\.userContextRevision, diskState.userContextRevision ?? 0)
        assignIfChanged(\.stagesCompleted, diskState.stagesCompleted ?? [])
    }

    private func tailEventsFromDisk() {
        let url = workspaceURL.appendingPathComponent("events.jsonl")
        guard let size = fileSize(url) else { return }
        if eventsByteOffset > size {
            events = []
            eventsByteOffset = 0
            assignIfChanged(\.rawEventCount, 0)
            assignIfChanged(\.compactEventCount, 0)
        }
        guard size > eventsByteOffset else { return }
        guard let handle = try? FileHandle(forReadingFrom: url) else { return }
        defer { try? handle.close() }
        do {
            try handle.seek(toOffset: eventsByteOffset)
            let data = handle.readDataToEndOfFile()
            eventsByteOffset = size
            guard let text = String(data: data, encoding: .utf8) else { return }
            let lines = text.split(separator: "\n", omittingEmptySubsequences: true)
            let decoded = lines.compactMap { EngineEvent.decode(from: String($0)) }
            if !lines.isEmpty {
                assignIfChanged(\.rawEventCount, rawEventCount + lines.count)
            }
            guard !decoded.isEmpty else { return }
            events.append(contentsOf: decoded)
            if events.count > maxRetainedEvents {
                events = Array(events.suffix(maxRetainedEvents))
            }
        } catch {
            return
        }
    }

    private func readSidecarsFromDisk() {
        assignIfChanged(\.costForecast, CostForecastDisk.load(from: workspaceURL))
        let live = LiveActivityDisk.load(from: workspaceURL)
        assignIfChanged(\.liveActivity, live?.active == false ? nil : live)
        let artifacts = LiveArtifactDisk.load(from: workspaceURL)
        if let artifacts, artifacts.active != false, !artifacts.isStale() {
            assignIfChanged(\.liveArtifacts, artifacts)
        } else {
            assignIfChanged(\.liveArtifacts, nil)
        }
        assignIfChanged(\.credentialRequest, CredentialRequest.latestPending(in: workspaceURL))
    }

    private func refreshEventCounts() {
        assignIfChanged(\.compactEventCount, events.filter(\.isCompactVisible).count)
    }

    private func rebuildEventListSnapshot() {
        assignIfChanged(
            \.eventListSnapshot,
            EventListSnapshot.build(
                events: events,
                liveArtifacts: liveArtifacts,
                currentStage: currentStage,
                workspaceURL: workspaceURL
            )
        )
    }

    private func applyEventAggregatesWhenStateTotalsAreMissing(_ diskState: ThreadDiskState?) {
        guard !events.isEmpty else { return }
        let totals = events.reduce((cost: 0.0, tokensIn: 0, tokensOut: 0)) { partial, event in
            guard event.type == "claude_done" || event.type == "claude_call_finished" else {
                return partial
            }
            return (
                partial.cost + (event.costUSD ?? 0),
                partial.tokensIn + (event.tokensIn ?? 0),
                partial.tokensOut + (event.tokensOut ?? 0)
            )
        }
        if (diskState?.costUSD ?? 0) <= 0, totals.cost > 0 {
            assignIfChanged(\.costUSD, totals.cost)
        }
        if (diskState?.tokensIn ?? 0) == 0, totals.tokensIn > 0 {
            assignIfChanged(\.tokensIn, totals.tokensIn)
        }
        if (diskState?.tokensOut ?? 0) == 0, totals.tokensOut > 0 {
            assignIfChanged(\.tokensOut, totals.tokensOut)
        }
    }

    private func assignIfChanged<Value: Equatable>(
        _ keyPath: ReferenceWritableKeyPath<ResearchThread, Value>,
        _ value: Value
    ) {
        if self[keyPath: keyPath] != value {
            self[keyPath: keyPath] = value
        }
    }

    private func fileSize(_ url: URL) -> UInt64? {
        guard let attrs = try? FileManager.default.attributesOfItem(atPath: url.path),
              let size = attrs[.size] as? NSNumber
        else {
            return nil
        }
        return size.uint64Value
    }

    // MARK: - Engine control

    func start(settings: AppSettings) {
        startEngine(settings: settings, resume: false, restart: false)
    }

    func resume(settings: AppSettings) {
        startEngine(settings: settings, resume: true, restart: false)
    }

    func restart(settings: AppSettings) {
        startEngine(settings: settings, resume: false, restart: true)
    }

    private func startEngine(settings: AppSettings, resume: Bool, restart: Bool) {
        guard engineProcess == nil else { return }
        error = nil
        lastErrorClass = nil
        lastSuggestedAction = nil
        status = .starting
        if !resume {
            startedAt = ISO8601DateFormatter.autoResearch.string(from: Date())
        }

        let proc = EngineProcess(
            workspaceURL: workspaceURL,
            mode: budgetMode,
            providerMode: providerMode,
            analysisLanguage: analysisLanguage,
            settings: settings,
            resume: resume,
            restart: restart
        )
        proc.onTerminate = { [weak self] _exitCode in
            Task { @MainActor in
                self?.engineProcess = nil
                self?.refreshFromDisk()
            }
        }
        engineProcess = proc
        do {
            try proc.start()
        } catch {
            status = .failed
            self.error = "Failed to start engine: \(error.localizedDescription)"
            engineProcess = nil
        }
    }

    func cancel(settings: AppSettings) {
        status = .cancelling
        let pythonPath = settings.pythonPath
        let workspace = workspaceURL.path
        Task {
            do {
                try await Self.runEngineCommand(
                    pythonPath: pythonPath,
                    arguments: [
                        "-m", "auto_research.engine", "cancel",
                        "--workspace", workspace,
                    ]
                )
                await MainActor.run {
                    self.refreshFromDisk()
                }
            } catch {
                await MainActor.run {
                    self.refreshFromDisk()
                    self.error = "Failed to request cancel: \(error.localizedDescription)"
                }
            }
        }
    }

    func requestPause(settings: AppSettings) {
        guard status == .starting || status == .running else { return }
        status = .pausing
        pauseRequestedAt = ISO8601DateFormatter.autoResearch.string(from: Date())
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
                    self.refreshFromDisk()
                }
            } catch {
                await MainActor.run {
                    self.refreshFromDisk()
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
        refreshFromDisk()
    }

    /// Open the workspace in the macOS Finder, with the workspace folder selected.
    func showInFinder() {
        NSWorkspace.shared.activateFileViewerSelecting([workspaceURL])
    }

    /// Open the manuscript. Prefers the rendered PDF when available, including
    /// older runs whose state did not persist `manuscript_pdf_path`.
    func openManuscript() {
        guard let url = preferredManuscriptURL() else { return }
        if url.pathExtension.caseInsensitiveCompare("pdf") == .orderedSame {
            openPDFInPreviewIfAvailable(url)
        } else {
            NSWorkspace.shared.open(url)
        }
    }

    func preferredManuscriptURL() -> URL? {
        if let explicitPDF = existingWorkspaceFile(manuscriptPdfPath) {
            return explicitPDF
        }
        let texURL = existingWorkspaceFile(manuscriptPath)
        if let texURL {
            let siblingPDF = texURL.deletingPathExtension().appendingPathExtension("pdf")
            if FileManager.default.fileExists(atPath: siblingPDF.path) {
                return siblingPDF
            }
        }
        if let discoveredPDF = newestManuscriptPDF(preferredDirectory: texURL?.deletingLastPathComponent()) {
            return discoveredPDF
        }
        return texURL
    }

    private func existingWorkspaceFile(_ relativeOrAbsolutePath: String?) -> URL? {
        guard let path = relativeOrAbsolutePath, !path.isEmpty else { return nil }
        let url = path.hasPrefix("/") ? URL(fileURLWithPath: path) : workspaceURL.appendingPathComponent(path)
        return FileManager.default.fileExists(atPath: url.path) ? url : nil
    }

    private func newestManuscriptPDF(preferredDirectory: URL?) -> URL? {
        var directories: [URL] = []
        if let preferredDirectory {
            directories.append(preferredDirectory)
        }
        directories.append(workspaceURL.appendingPathComponent("manuscripts", isDirectory: true))

        let fm = FileManager.default
        var seen = Set<String>()
        var pdfs: [URL] = []
        for directory in directories where !seen.contains(directory.path) {
            seen.insert(directory.path)
            guard let contents = try? fm.contentsOfDirectory(
                at: directory,
                includingPropertiesForKeys: [.contentModificationDateKey],
                options: [.skipsHiddenFiles]
            ) else { continue }
            pdfs.append(contentsOf: contents.filter { $0.pathExtension.caseInsensitiveCompare("pdf") == .orderedSame })
        }
        return pdfs.sorted { lhs, rhs in
            modificationDate(lhs) > modificationDate(rhs)
        }.first
    }

    private func modificationDate(_ url: URL) -> Date {
        (try? url.resourceValues(forKeys: [.contentModificationDateKey]).contentModificationDate) ?? .distantPast
    }

    private func openPDFInPreviewIfAvailable(_ url: URL) {
        let previewURL = URL(fileURLWithPath: "/System/Applications/Preview.app")
        guard FileManager.default.fileExists(atPath: previewURL.path) else {
            NSWorkspace.shared.open(url)
            return
        }
        let configuration = NSWorkspace.OpenConfiguration()
        NSWorkspace.shared.open([url], withApplicationAt: previewURL, configuration: configuration) { _, _ in }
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
        events.append(event)
        if events.count > maxRetainedEvents {
            events = Array(events.suffix(maxRetainedEvents))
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
            // Re-read state.json so manuscriptPdfPath populates from the
            // render_pdf stage that may have run just before engine_done.
            refreshFromDisk()
        case "stage_start":
            currentStage = event.stage
            status = .running
        case "stage_end":
            if let s = event.stage, !stagesCompleted.contains(s) {
                stagesCompleted.append(s)
            }
        case "claude_done", "claude_call_finished":
            if let c = event.costUSD { costUSD += c }
            if let kind = event.costKind { costKind = kind }
            if let mode = event.billingMode { billingMode = mode }
            if let i = event.tokensIn { tokensIn += i }
            if let o = event.tokensOut { tokensOut += o }
        case "cost_forecast":
            readSidecarsFromDisk()
        case "artifact_summary":
            readSidecarsFromDisk()
        case "qa_iteration":
            if let r = event.round { qaRoundsRun = r }
            if let s = event.score { qualityGateScore = s }
            if let f = event.fatalFlaws { fatalFlawsCount = f }
        case "error":
            if event.fatal == true {
                status = .failed
                error = event.message
                lastErrorClass = event.errorClass
                lastSuggestedAction = event.suggestedAction
            }
        case "pause_requested":
            status = .pausing
        case "pause_acknowledged":
            status = .paused
            currentStage = nil
            resumeMarkdownPath = event.data["resume_markdown_path"]?.asString
        case "credential_required":
            status = .paused
            currentStage = nil
            readSidecarsFromDisk()
        case "cancel_requested":
            status = .cancelling
        case "user_input_applied":
            userContextRevision += 1
        default:
            break
        }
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
