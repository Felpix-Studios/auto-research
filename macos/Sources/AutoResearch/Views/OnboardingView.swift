import SwiftUI

struct OnboardingView: View {
    @EnvironmentObject var settings: AppSettings

    @State private var checks: [CheckRow] = []
    @State private var isRunning: Bool = false

    struct CheckRow: Identifiable {
        let id = UUID()
        let label: String
        let detail: String?
        let ok: Bool
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("Setup check").font(.title2).bold()
            Text("Verify the engine and CLI dependencies are reachable.")
                .foregroundStyle(.secondary)

            GroupBox("Results") {
                if checks.isEmpty {
                    Text("Tap Run checks to begin.")
                        .foregroundStyle(.secondary)
                        .padding(8)
                        .frame(maxWidth: .infinity, alignment: .leading)
                } else {
                    VStack(alignment: .leading, spacing: 6) {
                        ForEach(checks) { row in
                            HStack(alignment: .firstTextBaseline) {
                                Image(systemName: row.ok ? "checkmark.circle.fill" : "xmark.circle.fill")
                                    .foregroundStyle(row.ok ? .green : .red)
                                VStack(alignment: .leading) {
                                    Text(row.label).bold()
                                    if let d = row.detail {
                                        Text(d)
                                            .font(.caption)
                                            .foregroundStyle(.secondary)
                                            .textSelection(.enabled)
                                            .fixedSize(horizontal: false, vertical: true)
                                    }
                                }
                                Spacer()
                            }
                        }
                    }
                    .padding(8)
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
            }

            HStack {
                Spacer()
                Button(isRunning ? "Running..." : "Run checks") { runChecks() }
                    .buttonStyle(.borderedProminent)
                    .disabled(isRunning)
            }
        }
        .padding(20)
        .frame(minWidth: 520, minHeight: 360)
    }

    private func runChecks() {
        // Snapshot paths off the main actor so the detached task is isolation-clean.
        let claudePath = settings.claudePath
        let pythonPath = settings.pythonPath
        isRunning = true
        Task.detached {
            let claude = Self.checkCommand(claudePath, ["--version"])
            let python = Self.checkCommand(pythonPath, ["--version"])
            let importAR = Self.checkCommand(pythonPath, ["-c", "import auto_research; print(auto_research.__version__)"])
            let pymupdf = Self.checkCommand(pythonPath, ["-c", "import pymupdf; print(pymupdf.__doc__ or 'ok')"])
            await MainActor.run {
                checks = [
                    CheckRow(label: "claude CLI", detail: claude.output, ok: claude.ok),
                    CheckRow(label: "python", detail: python.output, ok: python.ok),
                    CheckRow(label: "auto_research module", detail: importAR.output, ok: importAR.ok),
                    CheckRow(label: "pymupdf installed", detail: pymupdf.output, ok: pymupdf.ok),
                ]
                isRunning = false
            }
        }
    }

    nonisolated private static func checkCommand(_ launchPath: String, _ args: [String]) -> (ok: Bool, output: String) {
        guard !launchPath.isEmpty else {
            return (false, "No path configured.")
        }
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: launchPath)
        proc.arguments = args
        let pipe = Pipe()
        proc.standardOutput = pipe
        proc.standardError = pipe
        do {
            try proc.run()
        } catch {
            return (false, "Failed to launch: \(error.localizedDescription)")
        }
        proc.waitUntilExit()
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        let s = String(data: data, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        return (proc.terminationStatus == 0, s)
    }
}
