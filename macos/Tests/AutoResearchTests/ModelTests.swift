import Foundation
@testable import AutoResearch

/// Runs the existing check()-based helpers on module load. Globals at file scope
/// initialize lazily, but `_modelTests` is referenced from a synchronous test
/// runner (see runtime.swift bootstrap) which forces the closure to fire.
let _modelTests: Void = {
    do {
        try runtimeRecordDecodeAndEffectiveStatus()
        try sidecarDecodeModels()
        try threadStableIDAndEventAggregation()
        try threadReadsForecastLiveActivityAndCounts()
        try threadMapsStaleActiveStateToInterrupted()
        eventDisplayClassification()
        eventLocalTimeFormatting()
        researchFieldCases()
        stageCatalogResolution()
        stageCatalogOrderMatchesEngine()
        stageTimelineSubRoundDetection()
        engineEventNewAccessorsRoundTrip()
        engineEventOneLineSummaryForMidCallEvents()
        threadStatusFailedIsResumeable()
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

private func sidecarDecodeModels() throws {
    let forecastJSON = """
    {
      "schema_version": 1,
      "actual_cost_usd": 12.34,
      "projected_remaining_usd_low": 4.2,
      "projected_remaining_usd_mid": 8.1,
      "projected_remaining_usd_high": 15.9,
      "projected_total_usd_low": 16.54,
      "projected_total_usd_mid": 20.44,
      "projected_total_usd_high": 28.24,
      "current_stage": "analysis_loop",
      "model_mix": {"claude-sonnet-4-6": 0.31, "claude-opus-4-7": 0.69},
      "price_source": "Anthropic pricing docs; overrideable"
    }
    """.data(using: .utf8)!
    let forecast = try JSONDecoder().decode(CostForecastDisk.self, from: forecastJSON)
    check(forecast.valueText == "$12.34 / ~$20.44", "forecast value text")
    check(forecast.remainingText == "~$8.10 remaining", "forecast remaining text")
    check(forecast.modelMixCaption.contains("Opus 4.7"), "forecast model mix labels opus")

    let activityJSON = """
    {
      "schema_version": 1,
      "active": true,
      "run_id": "run-1",
      "stage": "lit_review",
      "started_at": "2026-01-01T00:00:00+00:00",
      "elapsed_s": 7.5,
      "tool_calls": 4,
      "last_tool_name": "WebSearch",
      "last_tool_preview": "query=test",
      "last_text_excerpt": "Reviewing citation chain",
      "attempt": 1,
      "trace_path": "traces/run-1/0001_lit_review"
    }
    """.data(using: .utf8)!
    let activity = try JSONDecoder().decode(LiveActivityDisk.self, from: activityJSON)
    check(activity.stage == "lit_review", "live activity stage decoded")
    check(activity.toolCalls == 4, "live activity tool count decoded")
    check(activity.startedAtDate != nil, "live activity start date decoded")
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

private func threadReadsForecastLiveActivityAndCounts() throws {
    let workspace = try makeWorkspace()
    try writeState(
        workspace,
        """
        {
          "workspace_path": "\(workspace.path)",
          "budget_mode": "fast-and-dirty",
          "status": "running",
          "current_stage": "lit_review",
          "stages_completed": []
        }
        """
    )
    try """
    {"type":"stage_start","ts":"2026-01-01T00:00:00+00:00","stage":"lit_review"}
    {"type":"claude_tool_call","ts":"2026-01-01T00:00:01+00:00","stage":"lit_review","tool_name":"Read"}
    {"type":"cost_forecast","ts":"2026-01-01T00:00:02+00:00","actual_cost_usd":1.0,"projected_total_usd_mid":2.0,"projected_remaining_usd_mid":1.0}
    """.write(to: workspace.appendingPathComponent("events.jsonl"), atomically: true, encoding: .utf8)
    let control = workspace.appendingPathComponent("control", isDirectory: true)
    try FileManager.default.createDirectory(at: control, withIntermediateDirectories: true)
    try """
    {"schema_version":1,"actual_cost_usd":1.0,"projected_remaining_usd_low":0.5,"projected_remaining_usd_mid":1.0,"projected_remaining_usd_high":2.0,"projected_total_usd_low":1.5,"projected_total_usd_mid":2.0,"projected_total_usd_high":3.0,"current_stage":"lit_review","model_mix":{"claude-sonnet-4-6":1.0},"price_source":"test"}
    """.write(to: control.appendingPathComponent("cost_forecast.json"), atomically: true, encoding: .utf8)
    try """
    {"schema_version":1,"active":true,"run_id":"run-1","stage":"lit_review","started_at":"2026-01-01T00:00:00+00:00","elapsed_s":5,"tool_calls":1,"last_tool_name":"Read","last_tool_preview":"file_path=x","last_text_excerpt":"Reading","attempt":null,"trace_path":"traces/run-1/0001_lit_review"}
    """.write(to: control.appendingPathComponent("live_activity.json"), atomically: true, encoding: .utf8)

    MainActor.assumeIsolated {
        let thread = ResearchThread(workspaceURL: workspace)
        check(thread.rawEventCount == 3, "thread raw event count")
        check(thread.compactEventCount == 2, "thread compact event count filters mid-call")
        check(thread.costForecast?.projectedTotalUSDMid == 2.0, "thread loads cost forecast")
        check(thread.liveActivity?.lastToolName == "Read", "thread loads live activity")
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

private func stageCatalogResolution() {
    // Canonical name resolves
    let dataFinder = StageCatalog.info(for: "data_finder")
    check(dataFinder?.key == "data_finder", "canonical key resolves")
    check(dataFinder?.displayName == "Data Finder", "data_finder display name")

    // Legacy alias resolves to the same stage
    let aliased = StageCatalog.info(for: "data_acquirer")
    check(aliased?.key == "data_finder", "data_acquirer alias resolves to data_finder")

    // Unknown name → nil
    check(StageCatalog.info(for: "nonexistent_stage") == nil, "unknown stage name returns nil")

    // Status: completed via alias
    let stage = StageCatalog.info(for: "data_finder")!
    check(
        StageCatalog.status(for: stage, currentStage: nil, stagesCompleted: ["data_acquirer"]) == .completed,
        "stage status matches via alias in stagesCompleted"
    )
    // Status: running
    check(
        StageCatalog.status(for: stage, currentStage: "data_finder", stagesCompleted: []) == .running,
        "stage status is running when currentStage matches"
    )
    // Status: pending
    check(
        StageCatalog.status(for: stage, currentStage: nil, stagesCompleted: ["ingest"]) == .pending,
        "stage status is pending otherwise"
    )
}

private func stageCatalogOrderMatchesEngine() {
    // Source of truth: auto_research/orchestrator.py STAGES.
    let expectedOrder = [
        "ingest", "topic_seed", "spec_seed", "lit_review", "research_design",
        "data_finder", "analysis_loop", "draft", "proofread_revise",
        "manuscript_review_loop", "final_polish", "report",
    ]
    let actual = StageCatalog.all.map(\.key)
    check(actual == expectedOrder, "StageCatalog order mirrors orchestrator.STAGES")

    // lit_review must come BEFORE data_finder (the user's bug report depended on this).
    let litIdx = StageCatalog.all.firstIndex { $0.key == "lit_review" }!
    let dataIdx = StageCatalog.all.firstIndex { $0.key == "data_finder" }!
    check(litIdx < dataIdx, "lit_review precedes data_finder")
}

private func stageTimelineSubRoundDetection() {
    // Loop stage with multiple prefixes (manuscript_review_loop)
    let loop = StageCatalog.info(for: "manuscript_review_loop")!
    check(loop.isLoop, "manuscript_review_loop is a loop stage")
    check(loop.loopInvocationPrefixes.contains("review_paper"), "loop has review_paper prefix")
    check(loop.loopInvocationPrefixes.contains("revise_paper"), "loop has revise_paper prefix")
    check(loop.loopInvocationPrefixes.contains("quality_gate"), "loop has quality_gate prefix")

    // Pattern matching
    check(
        StageTimelineView.matchesLoopSubRound(name: "review_paper_r1", prefix: "review_paper"),
        "review_paper_r1 matches review_paper prefix"
    )
    check(
        StageTimelineView.matchesLoopSubRound(name: "analysis_backtrack_r2", prefix: "analysis"),
        "analysis_backtrack_r2 matches analysis prefix"
    )
    check(
        !StageTimelineView.matchesLoopSubRound(name: "analysis_summary", prefix: "analysis"),
        "analysis_summary does not match (no _r or _backtrack)"
    )
    check(
        !StageTimelineView.matchesLoopSubRound(name: "review_paper_extra", prefix: "review_paper"),
        "review_paper_extra does not match (no _r or _backtrack)"
    )
}

private func engineEventNewAccessorsRoundTrip() {
    let errorEvent = EngineEvent(
        type: "error",
        ts: "2026-01-01T00:00:00+00:00",
        data: [
            "fatal": AnyCodable(true),
            "stage": AnyCodable("data_finder"),
            "message": AnyCodable("data_finder claude exited 1 (transient: idle_timeout)"),
            "error_class": AnyCodable("transient"),
            "transient_class": AnyCodable("idle_timeout"),
            "last_completed_stage": AnyCodable("lit_review"),
            "suggested_action": AnyCodable("resume"),
        ]
    )
    check(errorEvent.errorClass == "transient", "errorClass accessor")
    check(errorEvent.transientClass == "idle_timeout", "transientClass accessor")
    check(errorEvent.lastCompletedStage == "lit_review", "lastCompletedStage accessor")
    check(errorEvent.suggestedAction == "resume", "suggestedAction accessor")

    let toolEvent = EngineEvent(
        type: "claude_tool_call",
        ts: "2026-01-01T00:00:00+00:00",
        data: [
            "stage": AnyCodable("lit_review"),
            "tool_name": AnyCodable("WebSearch"),
            "input_preview": AnyCodable("query=zoning rent"),
        ]
    )
    check(toolEvent.toolName == "WebSearch", "toolName accessor")
    check(toolEvent.toolInputPreview == "query=zoning rent", "toolInputPreview accessor")

    let subagent = EngineEvent(
        type: "claude_subagent",
        ts: "2026-01-01T00:00:00+00:00",
        data: [
            "stage": AnyCodable("data_finder"),
            "subagent_label": AnyCodable("explorer"),
            "prompt_preview": AnyCodable("Find datasets…"),
        ]
    )
    check(subagent.subagentLabel == "explorer", "subagentLabel accessor")
    check(subagent.promptPreview == "Find datasets…", "promptPreview accessor on subagent event")
}

private func engineEventOneLineSummaryForMidCallEvents() {
    let toolCall = EngineEvent(
        type: "claude_tool_call",
        ts: "2026-01-01T00:00:00+00:00",
        data: [
            "stage": AnyCodable("lit_review"),
            "tool_name": AnyCodable("Read"),
            "input_preview": AnyCodable("file_path=/tmp/x.md"),
        ]
    )
    check(toolCall.oneLineSummary.contains("Read"), "tool_call summary mentions tool name")

    let progress = EngineEvent(
        type: "claude_progress",
        ts: "2026-01-01T00:00:00+00:00",
        data: [
            "stage": AnyCodable("data_finder"),
            "elapsed_s": AnyCodable(45.0),
            "tool_calls": AnyCodable(3),
        ]
    )
    check(progress.oneLineSummary.contains("data_finder"), "progress summary mentions stage")
    check(progress.oneLineSummary.contains("3"), "progress summary mentions tool count")

    let retry = EngineEvent(
        type: "claude_retry",
        ts: "2026-01-01T00:00:00+00:00",
        data: [
            "stage": AnyCodable("data_finder"),
            "transient_class": AnyCodable("idle_timeout"),
            "backoff_s": AnyCodable(30.0),
        ]
    )
    check(retry.oneLineSummary.contains("idle_timeout"), "retry summary mentions transient class")

    // EventDisplayKind classifies mid-call events distinctly
    check(EventDisplayKind.classify(toolCall) == .midCall, "tool_call classified as midCall")
    check(EventDisplayKind.classify(progress) == .midCall, "progress classified as midCall")
    check(!toolCall.isCompactVisible, "tool_call hidden in compact filter")
    check(!toolCall.isDetailedVisible, "tool_call hidden in detailed filter")
    let finished = EngineEvent(
        type: "claude_call_finished",
        ts: "2026-01-01T00:00:00+00:00",
        data: [
            "stage": AnyCodable("lit_review"),
            "duration_s": AnyCodable(3.0),
            "cost_usd": AnyCodable(1.5),
            "tool_calls": AnyCodable(2),
        ]
    )
    check(finished.isDetailedVisible, "finished claude call visible in detailed filter")
    check(!finished.isCompactVisible, "finished claude call hidden in compact filter")
}

private func threadStatusFailedIsResumeable() {
    // .failed used to be excluded from isResumeable. After the failure-recovery
    // work, failed threads should expose Resume so the user can re-enter the
    // pipeline from the last completed stage instead of nuking state.
    check(ThreadStatus.failed.isResumeable, "failed threads are resumeable")
    check(ThreadStatus.paused.isResumeable, "paused threads are resumeable")
    check(!ThreadStatus.running.isResumeable, "running threads are not resumeable")
    check(!ThreadStatus.done.isResumeable, "done threads are not resumeable")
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
