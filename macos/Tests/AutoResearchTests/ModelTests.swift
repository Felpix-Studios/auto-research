import Foundation
@testable import AutoResearch

let _modelTests: Void = {
    do {
        try runtimeRecordDecodeAndEffectiveStatus()
        try threadStableIDAndEventAggregation()
        try threadMapsStaleActiveStateToInterrupted()
        eventDisplayClassification()
        eventLocalTimeFormatting()
        researchFieldCases()
    } catch {
        fatalError("AutoResearch model tests failed: \(error)")
    }
}()

private func runtimeRecordDecodeAndEffectiveStatus() throws {
    let now = Date()
    let json = """
    {
      "schema_version": 1,
      "run_id": "run-1",
      "engine_pid": \(ProcessInfo.processInfo.processIdentifier),
      "engine_pgid": null,
      "active_child_pid": 456,
      "active_child_pgid": 456,
      "active_stage": "lit_review",
      "status": "running",
      "started_at": "\(ISO8601DateFormatter.autoResearch.string(from: now))",
      "last_heartbeat_at": "\(ISO8601DateFormatter.autoResearch.string(from: now))",
      "exit_code": null,
      "last_error": null
    }
    """.data(using: .utf8)!

    let record = try JSONDecoder().decode(RuntimeRecord.self, from: json)

    check(record.runID == "run-1", "runtime run id decoded")
    check(record.status == .running, "runtime status decoded")
    check(record.activeStage == "lit_review", "runtime active stage decoded")
    check(record.isLive(now: now), "runtime is live for current pid and fresh heartbeat")
    check(
        RuntimeRecord.effectiveStatus(diskStatus: .running, runtime: record, now: now) == .running,
        "live runtime preserves running status"
    )
    check(
        RuntimeRecord.effectiveStatus(diskStatus: .running, runtime: nil, now: now) == .interrupted,
        "missing runtime interrupts active disk status"
    )
}

private func threadStableIDAndEventAggregation() throws {
    let workspace = try makeWorkspace()
    try writeState(
        workspace,
        """
        {
          "workspace_path": "\(workspace.path)",
          "budget_mode": "fast-and-dirty",
          "status": "idle",
          "stages_completed": [],
          "cost_usd": 0,
          "tokens_in": 0,
          "tokens_out": 0
        }
        """
    )
    try """
    {"type":"claude_done","ts":"2026-01-01T00:00:00+00:00","cost_usd":1.25,"tokens_in":10,"tokens_out":20}
    {"type":"claude_done","ts":"2026-01-01T00:00:01+00:00","cost_usd":0.75,"tokens_in":5,"tokens_out":7}
    """.write(to: workspace.appendingPathComponent("events.jsonl"), atomically: true, encoding: .utf8)

    MainActor.assumeIsolated {
        let thread = ResearchThread(workspaceURL: workspace)
        check(thread.id == workspace.standardizedFileURL.path, "thread id is stable workspace path")
        check(thread.events.count == 2, "thread loads events")
        check(thread.events.first?.type == "claude_done", "events remain chronological")
        check(abs(thread.costUSD - 2.0) < 0.0001, "thread aggregates event costs")
        check(thread.tokensIn == 15, "thread aggregates input tokens")
        check(thread.tokensOut == 27, "thread aggregates output tokens")
    }
}

private func threadMapsStaleActiveStateToInterrupted() throws {
    let workspace = try makeWorkspace()
    try writeState(
        workspace,
        """
        {
          "workspace_path": "\(workspace.path)",
          "budget_mode": "caffeinated-post-doc",
          "status": "running",
          "current_stage": "analysis",
          "stages_completed": ["ingest"]
        }
        """
    )

    MainActor.assumeIsolated {
        let thread = ResearchThread(workspaceURL: workspace)
        check(thread.status == .interrupted, "stale active state becomes interrupted")
        check(thread.currentStage == nil, "interrupted thread clears current stage")
        check(thread.stagesCompleted == ["ingest"], "interrupted thread preserves completed stages")
    }
}

private func eventDisplayClassification() {
    let fatal = EngineEvent(
        type: "error",
        ts: "2026-01-01T00:00:00+00:00",
        data: ["fatal": AnyCodable(true)]
    )
    let artifact = EngineEvent(
        type: "file_created",
        ts: "2026-01-01T00:00:00+00:00",
        data: ["path": AnyCodable("manuscripts/paper.qmd")]
    )
    let input = EngineEvent(
        type: "user_input_applied",
        ts: "2026-01-01T00:00:00+00:00",
        data: [:]
    )

    check(EventDisplayKind.classify(fatal) == .error(fatal: true), "fatal error classified")
    check(EventDisplayKind.classify(artifact) == .artifact, "artifact classified")
    check(EventDisplayKind.classify(input) == .userInput, "user input classified")
}

private func eventLocalTimeFormatting() {
    let event = EngineEvent(
        type: "info",
        ts: "2026-01-01T12:00:00+00:00",
        data: [:]
    )
    let eastern = TimeZone(secondsFromGMT: -5 * 60 * 60)!
    check(event.localTimeString(timeZone: eastern) == "07:00:00", "event timestamp formats in supplied timezone")
}

private func researchFieldCases() {
    check(ResearchField.sociology.rawValue == "sociology", "sociology raw value matches engine")
    check(ResearchField.other.rawValue == "other", "other raw value matches engine")
    check(ResearchField.defaultCases == [.econ, .polisci, .sociology], "settings default fields exclude other")
    check(ResearchField.creationCases == [.econ, .polisci, .sociology, .other], "creation fields include other")
}

private func makeWorkspace() throws -> URL {
    let url = FileManager.default.temporaryDirectory
        .appendingPathComponent(UUID().uuidString, isDirectory: true)
    try FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
    return url
}

private func writeState(_ workspace: URL, _ text: String) throws {
    try text.write(
        to: workspace.appendingPathComponent("state.json"),
        atomically: true,
        encoding: .utf8
    )
}

private func check(_ condition: @autoclosure () -> Bool, _ message: String) {
    guard condition() else {
        fatalError("AutoResearch model test failed: \(message)")
    }
}
