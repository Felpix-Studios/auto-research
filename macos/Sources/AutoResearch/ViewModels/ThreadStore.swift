import Foundation

@MainActor
final class ThreadStore: ObservableObject {
    @Published var threads: [ResearchThread] = []

    private let settings: AppSettings
    private var monitorTask: Task<Void, Never>?
    private var selectedThreadID: ResearchThread.ID?
    private var lastPollByThreadID: [ResearchThread.ID: Date] = [:]
    private let selectedActivePollInterval: TimeInterval = 2
    private let unselectedActivePollInterval: TimeInterval = 5
    private let selectedInactivePollInterval: TimeInterval = 5
    private let unselectedInactivePollInterval: TimeInterval = 20

    init(settings: AppSettings) {
        self.settings = settings
        reload()
        startMonitoring()
    }

    deinit {
        monitorTask?.cancel()
    }

    func reload() {
        try? settings.ensureLibraryDirectoryExists()
        let fm = FileManager.default
        let libURL = settings.libraryDirectoryURL
        let contents = (try? fm.contentsOfDirectory(
            at: libURL,
            includingPropertiesForKeys: [.isDirectoryKey],
            options: [.skipsHiddenFiles]
        )) ?? []

        var loaded: [ResearchThread] = []
        for url in contents {
            if url.lastPathComponent.hasPrefix(".") { continue }
            var isDir: ObjCBool = false
            guard fm.fileExists(atPath: url.path, isDirectory: &isDir), isDir.boolValue else { continue }
            loaded.append(ResearchThread(workspaceURL: url))
        }
        self.threads = Self.displaySorted(loaded)
    }

    func updateSelection(_ id: ResearchThread.ID?) {
        selectedThreadID = id
        if let id, let thread = threads.first(where: { $0.id == id }) {
            thread.refreshFromDisk()
        }
    }

    func createThread(
        name: String,
        field: ResearchField,
        fieldLabel: String?,
        budget: BudgetMode,
        providerMode: ProviderMode,
        analysisLanguage: AnalysisLanguage,
        researchIdea: String,
        pdfURLs: [URL]
    ) throws -> ResearchThread {
        let slug = Self.slugify(name)
        guard !slug.isEmpty else {
            throw NSError(
                domain: "AutoResearch",
                code: 2,
                userInfo: [NSLocalizedDescriptionKey: "Name produced an empty slug; pick a name with at least one alphanumeric character."]
            )
        }
        let trimmedFieldLabel = fieldLabel?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        let trimmedResearchIdea = researchIdea.trimmingCharacters(in: .whitespacesAndNewlines)
        if field == .other && trimmedFieldLabel.isEmpty {
            throw NSError(
                domain: "AutoResearch",
                code: 6,
                userInfo: [NSLocalizedDescriptionKey: "Enter a field of study for Other."]
            )
        }
        if trimmedResearchIdea.isEmpty && pdfURLs.isEmpty {
            throw NSError(
                domain: "AutoResearch",
                code: 7,
                userInfo: [NSLocalizedDescriptionKey: "Add a research idea, upload PDF papers, or both."]
            )
        }

        try settings.ensureLibraryDirectoryExists()
        let workspaceURL = settings.libraryDirectoryURL.appendingPathComponent(slug, isDirectory: true)
        let fm = FileManager.default
        if fm.fileExists(atPath: workspaceURL.path) {
            let stateJSON = workspaceURL.appendingPathComponent("state.json")
            if fm.fileExists(atPath: stateJSON.path) {
                throw NSError(
                    domain: "AutoResearch",
                    code: 1,
                    userInfo: [NSLocalizedDescriptionKey: "A thread named '\(slug)' already exists."]
                )
            }
            try? fm.removeItem(at: workspaceURL)
        }

        if !AppSettings.pythonCanImportAutoResearch(pythonPath: settings.pythonPath) {
            let repo = AppSettings.discoverEngineRepoPath() ?? "<path-to-auto-research-repo>"
            throw NSError(
                domain: "AutoResearch",
                code: 5,
                userInfo: [NSLocalizedDescriptionKey: """
                The selected Python at \(settings.pythonPath) cannot import the auto_research package.

                Either open Settings → Paths and choose a Python that has it installed, or run in Terminal:
                    \(settings.pythonPath) -m pip install -e \(repo)
                """]
            )
        }

        try fm.createDirectory(at: workspaceURL, withIntermediateDirectories: true)
        var keepWorkspace = false
        defer {
            if !keepWorkspace {
                try? fm.removeItem(at: workspaceURL)
            }
        }

        let papersDir = workspaceURL.appendingPathComponent("references/papers", isDirectory: true)
        try fm.createDirectory(at: papersDir, withIntermediateDirectories: true)

        for pdf in pdfURLs {
            let dest = Self.uniqueDestination(
                for: pdf.lastPathComponent,
                in: papersDir,
                fileManager: fm
            )
            try fm.copyItem(at: pdf, to: dest)
        }

        let author = settings.defaultAuthor.isEmpty ? "Unknown Author" : settings.defaultAuthor
        let initProcess = Process()
        initProcess.executableURL = URL(fileURLWithPath: settings.pythonPath)
        var arguments = [
            "-m", "auto_research.engine", "init",
            "--workspace", workspaceURL.path,
            "--field", field.rawValue,
            "--author", author,
            "--project-name", name,
            "--institution", settings.defaultInstitution,
            "--mode", budget.rawValue,
            "--provider-mode", providerMode.rawValue,
            "--analysis-language", analysisLanguage.rawValue,
            "--plugin-source-mode", settings.pluginSourceMode,
        ]
        if settings.pluginSourceMode == "installed" {
            arguments.append(contentsOf: ["--installed-plugin-path", settings.installedPluginURL.path])
        }
        if field == .other {
            arguments.append(contentsOf: ["--field-label", trimmedFieldLabel])
        }
        if !trimmedResearchIdea.isEmpty {
            arguments.append(contentsOf: ["--research-idea", trimmedResearchIdea])
        }
        initProcess.arguments = arguments
        let stderrPipe = Pipe()
        initProcess.standardError = stderrPipe
        initProcess.standardOutput = Pipe()
        var environment = ProcessInfo.processInfo.environment
        if let bundleURL = Bundle.main.resourceURL?
            .appendingPathComponent("BundledPlugins", isDirectory: true)
            .appendingPathComponent("social-science-research", isDirectory: true),
           FileManager.default.fileExists(atPath: bundleURL.appendingPathComponent(".claude-plugin/plugin.json").path) {
            environment["AUTO_RESEARCH_PLUGIN_BUNDLE_ROOT"] = bundleURL.path
        }
        initProcess.environment = environment

        do {
            try initProcess.run()
        } catch {
            throw NSError(
                domain: "AutoResearch",
                code: 3,
                userInfo: [NSLocalizedDescriptionKey: "Failed to launch python: \(error.localizedDescription)"]
            )
        }
        initProcess.waitUntilExit()

        if initProcess.terminationStatus != 0 {
            let stderrData = stderrPipe.fileHandleForReading.readDataToEndOfFile()
            let stderrText = String(data: stderrData, encoding: .utf8) ?? ""
            throw NSError(
                domain: "AutoResearch",
                code: Int(initProcess.terminationStatus),
                userInfo: [
                    NSLocalizedDescriptionKey: "engine init exited \(initProcess.terminationStatus): \(stderrText)"
                ]
            )
        }

        let thread = ResearchThread(workspaceURL: workspaceURL)
        thread.budgetMode = budget
        thread.analysisLanguage = analysisLanguage
        threads.append(thread)
        threads = Self.displaySorted(threads)
        keepWorkspace = true
        return thread
    }

    func deleteThread(_ thread: ResearchThread) {
        if thread.status.isActive {
            thread.cancel(settings: settings)
        }
        try? FileManager.default.trashItem(at: thread.workspaceURL, resultingItemURL: nil)
        if let idx = threads.firstIndex(where: { $0.id == thread.id }) {
            threads.remove(at: idx)
        } else if let idx = threads.firstIndex(where: { $0.workspaceURL == thread.workspaceURL }) {
            threads.remove(at: idx)
        }
    }

    private static func slugify(_ raw: String) -> String {
        let lowered = raw.lowercased()
        let allowed = Set("abcdefghijklmnopqrstuvwxyz0123456789")
        var out = ""
        var lastWasDash = false
        for ch in lowered {
            if allowed.contains(ch) {
                out.append(ch)
                lastWasDash = false
            } else {
                if !lastWasDash {
                    out.append("-")
                    lastWasDash = true
                }
            }
        }
        while out.hasPrefix("-") { out.removeFirst() }
        while out.hasSuffix("-") { out.removeLast() }
        return out
    }

    nonisolated static func uniqueDestination(
        for fileName: String,
        in directory: URL,
        fileManager: FileManager = .default
    ) -> URL {
        let original = directory.appendingPathComponent(fileName)
        if !fileManager.fileExists(atPath: original.path) {
            return original
        }

        let nsName = fileName as NSString
        let base = nsName.deletingPathExtension.isEmpty ? "paper" : nsName.deletingPathExtension
        let ext = nsName.pathExtension
        var suffix = 2
        while true {
            let candidateName = ext.isEmpty ? "\(base)-\(suffix)" : "\(base)-\(suffix).\(ext)"
            let candidate = directory.appendingPathComponent(candidateName)
            if !fileManager.fileExists(atPath: candidate.path) {
                return candidate
            }
            suffix += 1
        }
    }

    static func displaySorted(_ threads: [ResearchThread]) -> [ResearchThread] {
        threads.sorted(by: displayPrecedes)
    }

    static func displayPrecedes(_ lhs: ResearchThread, _ rhs: ResearchThread) -> Bool {
        let lhsActive = lhs.status.isActive
        let rhsActive = rhs.status.isActive
        if lhsActive != rhsActive {
            return lhsActive
        }
        if lhs.sortDate != rhs.sortDate {
            return lhs.sortDate > rhs.sortDate
        }
        return lhs.name.localizedCaseInsensitiveCompare(rhs.name) == .orderedAscending
    }

    private func startMonitoring() {
        monitorTask?.cancel()
        monitorTask = Task { @MainActor [weak self] in
            while !Task.isCancelled {
                self?.pollThreads()
                try? await Task.sleep(nanoseconds: 1_000_000_000)
            }
        }
    }

    private func pollThreads() {
        let now = Date()
        var didRefresh = false
        for thread in threads {
            let isSelected = thread.id == selectedThreadID
            let interval = pollInterval(isSelected: isSelected, isActive: thread.status.isActive)
            let last = lastPollByThreadID[thread.id] ?? .distantPast
            guard now.timeIntervalSince(last) >= interval else { continue }
            thread.refreshFromDisk()
            lastPollByThreadID[thread.id] = now
            didRefresh = true
        }
        if didRefresh {
            let sorted = Self.displaySorted(threads)
            if sorted.map(\.id) != threads.map(\.id) {
                threads = sorted
            }
        }
    }

    private func pollInterval(isSelected: Bool, isActive: Bool) -> TimeInterval {
        switch (isSelected, isActive) {
        case (true, true):
            return selectedActivePollInterval
        case (false, true):
            return unselectedActivePollInterval
        case (true, false):
            return selectedInactivePollInterval
        case (false, false):
            return unselectedInactivePollInterval
        }
    }
}
