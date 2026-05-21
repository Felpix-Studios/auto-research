import Foundation
import SwiftUI

/// User-tunable settings, persisted to UserDefaults. Bindings flow through @Published so
/// SwiftUI views update when settings change.
@MainActor
final class AppSettings: ObservableObject {
    @Published var claudePath: String { didSet { defaults.set(claudePath, forKey: Keys.claudePath) } }
    @Published var codexPath: String { didSet { defaults.set(codexPath, forKey: Keys.codexPath) } }
    @Published var pythonPath: String {
        didSet {
            defaults.set(pythonPath, forKey: Keys.pythonPath)
            budgetCostEstimates = Self.loadBudgetCostEstimates(pythonPath: pythonPath)
        }
    }
    @Published var libraryDirectoryPath: String { didSet { defaults.set(libraryDirectoryPath, forKey: Keys.libraryDirectory) } }
    @Published var defaultBudgetMode: BudgetMode { didSet { defaults.set(defaultBudgetMode.rawValue, forKey: Keys.defaultBudget) } }
    @Published var defaultField: ResearchField { didSet { defaults.set(defaultField.rawValue, forKey: Keys.defaultField) } }
    @Published var defaultAuthor: String { didSet { defaults.set(defaultAuthor, forKey: Keys.defaultAuthor) } }
    @Published var defaultInstitution: String { didSet { defaults.set(defaultInstitution, forKey: Keys.defaultInstitution) } }
    @Published var ingestModel: String { didSet { defaults.set(ingestModel, forKey: Keys.ingestModel) } }
    @Published var reasoningModel: String { didSet { defaults.set(reasoningModel, forKey: Keys.reasoningModel) } }
    @Published var pluginModel: String { didSet { defaults.set(pluginModel, forKey: Keys.pluginModel) } }
    @Published var useInstalledPlugin: Bool { didSet { defaults.set(useInstalledPlugin, forKey: Keys.useInstalledPlugin) } }
    @Published var installedPluginPath: String { didSet { defaults.set(installedPluginPath, forKey: Keys.installedPluginPath) } }
    @Published var codexModel: String { didSet { defaults.set(codexModel, forKey: Keys.codexModel) } }
    @Published var anthropicIngestModel: String { didSet { defaults.set(anthropicIngestModel, forKey: Keys.anthropicIngestModel) } }
    @Published var anthropicReasoningModel: String { didSet { defaults.set(anthropicReasoningModel, forKey: Keys.anthropicReasoningModel) } }
    @Published var anthropicPluginModel: String { didSet { defaults.set(anthropicPluginModel, forKey: Keys.anthropicPluginModel) } }
    @Published var openAIIngestModel: String { didSet { defaults.set(openAIIngestModel, forKey: Keys.openAIIngestModel) } }
    @Published var openAIReasoningModel: String { didSet { defaults.set(openAIReasoningModel, forKey: Keys.openAIReasoningModel) } }
    @Published var openAIPluginModel: String { didSet { defaults.set(openAIPluginModel, forKey: Keys.openAIPluginModel) } }
    @Published var budgetCostEstimates: [BudgetMode: String] = [:]

    private let defaults: UserDefaults

    private enum Keys {
        static let claudePath = "auto_research.claudePath"
        static let codexPath = "auto_research.codexPath"
        static let pythonPath = "auto_research.pythonPath"
        static let libraryDirectory = "auto_research.libraryDirectory"
        static let defaultBudget = "auto_research.defaultBudget"
        static let defaultField = "auto_research.defaultField"
        static let defaultAuthor = "auto_research.defaultAuthor"
        static let defaultInstitution = "auto_research.defaultInstitution"
        static let ingestModel = "auto_research.ingestModel"
        static let reasoningModel = "auto_research.reasoningModel"
        static let pluginModel = "auto_research.pluginModel"
        static let useInstalledPlugin = "auto_research.useInstalledPlugin"
        static let installedPluginPath = "auto_research.installedPluginPath"
        static let codexPluginSourcePath = "auto_research.codexPluginSourcePath"
        static let codexModel = "auto_research.codexModel"
        static let anthropicIngestModel = "auto_research.anthropicIngestModel"
        static let anthropicReasoningModel = "auto_research.anthropicReasoningModel"
        static let anthropicPluginModel = "auto_research.anthropicPluginModel"
        static let openAIIngestModel = "auto_research.openAIIngestModel"
        static let openAIReasoningModel = "auto_research.openAIReasoningModel"
        static let openAIPluginModel = "auto_research.openAIPluginModel"
    }

    init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
        self.claudePath = defaults.string(forKey: Keys.claudePath) ?? Self.discoverBinary("claude")
        self.codexPath = defaults.string(forKey: Keys.codexPath) ?? Self.discoverBinary("codex")
        if let saved = defaults.string(forKey: Keys.pythonPath), Self.pythonCanImportAutoResearch(pythonPath: saved) {
            self.pythonPath = saved
        } else {
            let discovered = Self.discoverPython()
            self.pythonPath = discovered
            defaults.set(discovered, forKey: Keys.pythonPath)
        }
        self.libraryDirectoryPath = defaults.string(forKey: Keys.libraryDirectory) ?? Self.defaultLibraryDirectory()
        if let raw = defaults.string(forKey: Keys.defaultBudget), let mode = BudgetMode(rawValue: raw) {
            self.defaultBudgetMode = mode
        } else {
            self.defaultBudgetMode = .caffeinatedPostDoc
        }
        if let raw = defaults.string(forKey: Keys.defaultField),
           let f = ResearchField(rawValue: raw),
           ResearchField.defaultCases.contains(f) {
            self.defaultField = f
        } else {
            self.defaultField = .econ
        }
        self.defaultAuthor = defaults.string(forKey: Keys.defaultAuthor) ?? "auto-research agent"
        self.defaultInstitution = defaults.string(forKey: Keys.defaultInstitution) ?? "auto-research"
        self.ingestModel = defaults.string(forKey: Keys.ingestModel) ?? ""
        self.reasoningModel = defaults.string(forKey: Keys.reasoningModel) ?? ""
        self.pluginModel = defaults.string(forKey: Keys.pluginModel) ?? ""
        let migratedPluginPath = defaults.string(forKey: Keys.installedPluginPath)
            ?? defaults.string(forKey: Keys.codexPluginSourcePath)
            ?? "\(NSHomeDirectory())/Developer/2026/social-science-research"
        self.installedPluginPath = migratedPluginPath
        self.useInstalledPlugin = defaults.object(forKey: Keys.useInstalledPlugin) == nil
            ? false
            : defaults.bool(forKey: Keys.useInstalledPlugin)
        self.codexModel = defaults.string(forKey: Keys.codexModel) ?? ""
        self.anthropicIngestModel = defaults.string(forKey: Keys.anthropicIngestModel) ?? ""
        self.anthropicReasoningModel = defaults.string(forKey: Keys.anthropicReasoningModel) ?? ""
        self.anthropicPluginModel = defaults.string(forKey: Keys.anthropicPluginModel) ?? ""
        self.openAIIngestModel = defaults.string(forKey: Keys.openAIIngestModel) ?? ""
        self.openAIReasoningModel = defaults.string(forKey: Keys.openAIReasoningModel) ?? ""
        self.openAIPluginModel = defaults.string(forKey: Keys.openAIPluginModel) ?? ""
        self.budgetCostEstimates = Self.loadBudgetCostEstimates(pythonPath: self.pythonPath)
    }

    var libraryDirectoryURL: URL {
        URL(fileURLWithPath: (libraryDirectoryPath as NSString).expandingTildeInPath, isDirectory: true)
    }

    var pluginSourceMode: String {
        useInstalledPlugin ? "installed" : "bundled"
    }

    var installedPluginURL: URL {
        URL(fileURLWithPath: (installedPluginPath as NSString).expandingTildeInPath, isDirectory: true)
    }

    var installedPluginExists: Bool {
        FileManager.default.fileExists(
            atPath: installedPluginURL.appendingPathComponent(".claude-plugin/plugin.json").path
        ) || FileManager.default.fileExists(
            atPath: installedPluginURL.appendingPathComponent(".codex-plugin/plugin.json").path
        )
    }

    var bundledPluginVersion: String? {
        guard let manifest = bundledPluginManifest else { return "1.0.4" }
        return manifest["plugin_version"] as? String ?? manifest["version"] as? String ?? "1.0.4"
    }

    var bundledPluginStatus: String {
        bundledPluginResourceURL == nil ? "Bundled via Python package" : "Bundled in app resources"
    }

    var selectedPluginSourceLabel: String {
        if useInstalledPlugin {
            return installedPluginExists ? "Installed" : "Bundled fallback"
        }
        return "Bundled"
    }

    var codexPluginSourceURL: URL { installedPluginURL }
    var codexPluginSourceExists: Bool { installedPluginExists }

    func ensureLibraryDirectoryExists() throws {
        try FileManager.default.createDirectory(at: libraryDirectoryURL, withIntermediateDirectories: true)
    }

    private var bundledPluginResourceURL: URL? {
        let candidate = Bundle.main.resourceURL?
            .appendingPathComponent("BundledPlugins", isDirectory: true)
            .appendingPathComponent("social-science-research", isDirectory: true)
        guard let candidate,
              FileManager.default.fileExists(
                atPath: candidate.appendingPathComponent(".claude-plugin/plugin.json").path
              ) else {
            return nil
        }
        return candidate
    }

    private var bundledPluginManifest: [String: Any]? {
        guard let url = bundledPluginResourceURL?.appendingPathComponent("auto_research_bundle.json"),
              let data = try? Data(contentsOf: url),
              let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            return nil
        }
        return object
    }

    // MARK: - Discovery helpers

    /// Default library location: ~/Documents/auto-research
    static func defaultLibraryDirectory() -> String {
        let docs = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask).first
            ?? URL(fileURLWithPath: NSHomeDirectory()).appendingPathComponent("Documents")
        return docs.appendingPathComponent("auto-research").path
    }

    /// Search common install locations for a Python interpreter, preferring one
    /// that can actually import auto_research. Falls back to the first existing
    /// interpreter so the user can see the error and fix it in Settings.
    static func discoverPython() -> String {
        let home = NSHomeDirectory()
        let candidates = [
            "\(home)/miniconda3/bin/python3",
            "\(home)/anaconda3/bin/python3",
            "\(home)/.pyenv/shims/python3",
            "\(home)/.local/bin/python3",
            "/opt/homebrew/bin/python3",
            "/usr/local/bin/python3",
            "/usr/bin/python3",
        ]
        let existing = candidates.filter { FileManager.default.isExecutableFile(atPath: $0) }
        for c in existing where pythonCanImportAutoResearch(pythonPath: c) {
            return c
        }
        if let first = existing.first { return first }
        return runWhich("python3") ?? "/usr/local/bin/python3"
    }

    /// Returns true if the given Python can `import auto_research`. Runs from /tmp so
    /// sys.path[0] (the cwd) can't fake a successful import from a sibling source tree.
    static func pythonCanImportAutoResearch(pythonPath: String) -> Bool {
        guard !pythonPath.isEmpty, FileManager.default.isExecutableFile(atPath: pythonPath) else {
            return false
        }
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: pythonPath)
        proc.arguments = ["-c", "import auto_research"]
        proc.standardOutput = Pipe()
        proc.standardError = Pipe()
        proc.currentDirectoryURL = URL(fileURLWithPath: NSTemporaryDirectory())
        do {
            try proc.run()
        } catch {
            return false
        }
        proc.waitUntilExit()
        return proc.terminationStatus == 0
    }

    /// Best-effort: locate the auto-research source repo so we can suggest the exact
    /// `pip install -e <repo>` command. Looks adjacent to the running .app, then in a
    /// known default Developer/ path.
    static func discoverEngineRepoPath() -> String? {
        let fm = FileManager.default
        let bundle = Bundle.main.bundleURL
        var candidates: [URL] = []
        candidates.append(bundle.deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent())
        candidates.append(bundle.deletingLastPathComponent().deletingLastPathComponent())
        candidates.append(URL(fileURLWithPath: NSHomeDirectory()).appendingPathComponent("Developer/2026/auto-research"))
        for c in candidates {
            if fm.fileExists(atPath: c.appendingPathComponent("pyproject.toml").path),
               fm.fileExists(atPath: c.appendingPathComponent("auto_research").path) {
                return c.path
            }
        }
        return nil
    }

    static func loadBudgetCostEstimates(pythonPath: String) -> [BudgetMode: String] {
        guard !pythonPath.isEmpty, FileManager.default.isExecutableFile(atPath: pythonPath) else {
            return [:]
        }
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: pythonPath)
        proc.arguments = [
            "-m", "auto_research.engine",
            "cost-estimates",
            "--mode", "all",
            "--format", "json",
        ]
        let stdout = Pipe()
        proc.standardOutput = stdout
        proc.standardError = Pipe()
        do {
            try proc.run()
        } catch {
            return [:]
        }
        proc.waitUntilExit()
        guard proc.terminationStatus == 0 else {
            return [:]
        }
        let data = stdout.fileHandleForReading.readDataToEndOfFile()
        guard let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let modes = object["modes"] as? [String: Any]
        else {
            return [:]
        }
        var out: [BudgetMode: String] = [:]
        for (rawMode, rawEstimate) in modes {
            guard let mode = BudgetMode(rawValue: rawMode),
                  let estimate = rawEstimate as? [String: Any],
                  let label = estimate["cost_label"] as? String,
                  !label.isEmpty
            else {
                continue
            }
            out[mode] = label
        }
        return out
    }

    /// Search common install locations for an executable.
    static func discoverBinary(_ name: String) -> String {
        let candidates = [
            "/opt/homebrew/bin/\(name)",
            "/usr/local/bin/\(name)",
            "/usr/bin/\(name)",
            "\(NSHomeDirectory())/.local/bin/\(name)",
            "\(NSHomeDirectory())/miniconda3/bin/\(name)",
            "\(NSHomeDirectory())/anaconda3/bin/\(name)",
            "\(NSHomeDirectory())/.claude/bin/\(name)",
        ]
        for c in candidates {
            if FileManager.default.isExecutableFile(atPath: c) {
                return c
            }
        }
        // Last resort — try `/usr/bin/env which`. This works in development.
        return runWhich(name) ?? "/usr/local/bin/\(name)"
    }

    private static func runWhich(_ name: String) -> String? {
        let proc = Process()
        proc.launchPath = "/usr/bin/env"
        proc.arguments = ["which", name]
        let pipe = Pipe()
        proc.standardOutput = pipe
        proc.standardError = Pipe()
        do {
            try proc.run()
        } catch {
            return nil
        }
        proc.waitUntilExit()
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        let s = String(data: data, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines)
        return (s?.isEmpty == false) ? s : nil
    }
}
