import Foundation
#if canImport(XCTest)
import XCTest
#endif
@testable import AutoResearch

/// Runs the existing check()-based helpers on module load. Globals at file scope
/// initialize lazily, but `_modelTests` is referenced from a synchronous test
/// method below, which forces the closure to fire under XCTest discovery.
let _modelTests: Void = {
    do {
        try runtimeRecordDecodeAndEffectiveStatus()
        try sidecarDecodeModels()
        try threadStableIDAndEventAggregation()
        try threadReadsForecastLiveActivityAndCounts()
        try threadMapsStaleActiveStateToInterrupted()
        try threadDisplaySortActiveThenRecent()
        try threadStoreUniqueDestinationAvoidsFilenameCollisions()
        eventDisplayClassification()
        eventLocalTimeFormatting()
        researchFieldCases()
        try appSettingsFirstLaunchDefaults()
        try analysisLanguageDecoding()
        try threadDiskStateDecodesAnalysisLanguage()
        budgetModeSummaries()
        stageCatalogResolution()
        stageCatalogOrderMatchesEngine()
        stageWindowModelDerivation()
        eventActivityGrouping()
        stageTimelineSubRoundDetection()
        engineEventNewAccessorsRoundTrip()
        engineEventOneLineSummaryForMidCallEvents()
        try providerModeDecodingAndEventLabels()
        threadStatusFailedIsResumeable()
        try threadDecodesManuscriptPdfPath()
        try threadPrefersExistingSiblingPdfForOldRuns()
        try threadUsesExplicitManuscriptPdfPathFirst()
        qaIterationGroupsUnderManuscriptReviewLoop()
    } catch {
        fatalError("AutoResearch model tests failed: \(error)")
    }
}()

#if canImport(XCTest)
final class AutoResearchModelTests: XCTestCase {
    func testModelHelpers() {
        _ = _modelTests
    }
}
#endif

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
      "model_mix": {"claude-sonnet-4-6": 0.31, "claude-opus-4-8": 0.69},
      "price_source": "Anthropic pricing docs; overrideable"
    }
    """.data(using: .utf8)!
    let forecast = try JSONDecoder().decode(CostForecastDisk.self, from: forecastJSON)
    check(forecast.valueText == "$12.34", "forecast value text")
    check(forecast.actualText == "$12.34", "forecast actual-only text")
    check(forecast.remainingText == "~$8.10 remaining", "forecast remaining text")
    check(forecast.modelMixCaption.contains("Opus 4.8"), "forecast model mix labels opus")
    check(forecast.tooltipText.contains("Forecast total range"), "forecast tooltip keeps range")

    let forecastV2JSON = """
    {
      "schema_version": 2,
      "actual_cost_usd": 12.34,
      "estimated_inflight_usd_mid": 0.44,
      "display_spend_usd_mid": 12.78,
      "projected_remaining_usd_low": 4.2,
      "projected_remaining_usd_mid": 8.1,
      "projected_remaining_usd_high": 15.9,
      "projected_total_usd_low": 16.98,
      "projected_total_usd_mid": 20.88,
      "projected_total_usd_high": 28.68,
      "current_stage": "analysis_loop",
      "active_call_stage": "analysis_r1",
      "confidence": "low",
      "basis": "active call estimate",
      "model_mix": {"claude-sonnet-4-6": 0.31, "claude-opus-4-8": 0.69},
      "price_source": "Anthropic pricing docs; bundled rates overrideable",
      "price_source_url": "https://docs.anthropic.com/en/docs/about-claude/pricing",
      "price_checked_at": "2026-05-17",
      "pricing_stale": false
    }
    """.data(using: .utf8)!
    let forecastV2 = try JSONDecoder().decode(CostForecastDisk.self, from: forecastV2JSON)
    check(forecastV2.schemaVersion == 2, "forecast v2 schema decoded")
    check(forecastV2.estimatedInflightUSDMid == 0.44, "forecast v2 in-flight estimate decoded")
    check(forecastV2.valueText == "$12.78", "forecast v2 display spend value text")
    check(forecastV2.tooltipText.contains("In-flight estimate"), "forecast v2 tooltip shows in-flight estimate")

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

    let artifactsJSON = """
    {
      "schema_version": 1,
      "active": true,
      "stage": "analysis_loop",
      "updated_at": "2026-01-01T00:00:10+00:00",
      "created_count": 2,
      "modified_count": 5,
      "latest_path": "output/tables/table_main.tex",
      "latest_change": "modified",
      "recent_files": [
        {"path": "output/tables/table_main.tex", "change": "modified", "size_bytes": 123, "extension": "tex"}
      ]
    }
    """.data(using: .utf8)!
    let artifacts = try JSONDecoder().decode(LiveArtifactDisk.self, from: artifactsJSON)
    check(artifacts.stage == "analysis_loop", "live artifacts stage decoded")
    check(artifacts.createdCount == 2, "live artifacts created count decoded")
    check(artifacts.recentFiles.first?.path == "output/tables/table_main.tex", "live artifact recent file decoded")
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
    """.write(to: workspace.appendingPathComponent("events.jsonl"), atomically: true, encoding: .utf8)
    let control = workspace.appendingPathComponent("control", isDirectory: true)
    try FileManager.default.createDirectory(at: control, withIntermediateDirectories: true)
    try """
    {"schema_version":1,"actual_cost_usd":1.0,"projected_remaining_usd_low":0.5,"projected_remaining_usd_mid":1.0,"projected_remaining_usd_high":2.0,"projected_total_usd_low":1.5,"projected_total_usd_mid":2.0,"projected_total_usd_high":3.0,"current_stage":"lit_review","model_mix":{"claude-sonnet-4-6":1.0},"price_source":"test"}
    """.write(to: control.appendingPathComponent("cost_forecast.json"), atomically: true, encoding: .utf8)
    try """
    {"schema_version":1,"active":true,"run_id":"run-1","stage":"lit_review","started_at":"2026-01-01T00:00:00+00:00","elapsed_s":5,"tool_calls":1,"last_tool_name":"Read","last_tool_preview":"file_path=x","last_text_excerpt":"Reading","attempt":null,"trace_path":"traces/run-1/0001_lit_review"}
    """.write(to: control.appendingPathComponent("live_activity.json"), atomically: true, encoding: .utf8)
    let liveArtifactUpdatedAt = ISO8601DateFormatter.autoResearch.string(from: Date())
    try """
    {"schema_version":1,"active":true,"stage":"lit_review","updated_at":"\(liveArtifactUpdatedAt)","created_count":1,"modified_count":2,"latest_path":"quality_reports/lit_review.md","latest_change":"modified","recent_files":[{"path":"quality_reports/lit_review.md","change":"modified","size_bytes":44,"extension":"md"}]}
    """.write(to: control.appendingPathComponent("live_artifacts.json"), atomically: true, encoding: .utf8)

    MainActor.assumeIsolated {
        let thread = ResearchThread(workspaceURL: workspace)
        check(thread.rawEventCount == 2, "thread raw event count")
        check(thread.compactEventCount == 1, "thread compact event count filters mid-call")
        check(thread.costForecast?.projectedTotalUSDMid == 2.0, "thread loads cost forecast")
        check(thread.liveActivity?.lastToolName == "Read", "thread loads live activity")
        check(thread.liveArtifacts?.latestPath == "quality_reports/lit_review.md", "thread loads live artifacts")
        check(thread.eventListSnapshot.events.count == 2, "thread rebuilds event list snapshot")
        check(!thread.eventListSnapshot.activityGroups.isEmpty, "thread snapshot precomputes activity groups")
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

private func threadDisplaySortActiveThenRecent() throws {
    let olderWorkspace = try makeWorkspace()
    let newerWorkspace = try makeWorkspace()
    let activeWorkspace = try makeWorkspace()
    try writeState(
        olderWorkspace,
        """
        {
          "workspace_path": "\(olderWorkspace.path)",
          "budget_mode": "fast-and-dirty",
          "status": "idle",
          "started_at": "2026-01-01T00:00:00+00:00",
          "stages_completed": []
        }
        """
    )
    try writeState(
        newerWorkspace,
        """
        {
          "workspace_path": "\(newerWorkspace.path)",
          "budget_mode": "fast-and-dirty",
          "status": "idle",
          "started_at": "2026-01-03T00:00:00+00:00",
          "stages_completed": []
        }
        """
    )
    try writeState(
        activeWorkspace,
        """
        {
          "workspace_path": "\(activeWorkspace.path)",
          "budget_mode": "fast-and-dirty",
          "status": "idle",
          "started_at": "2026-01-02T00:00:00+00:00",
          "stages_completed": []
        }
        """
    )

    MainActor.assumeIsolated {
        let older = ResearchThread(workspaceURL: olderWorkspace)
        let newer = ResearchThread(workspaceURL: newerWorkspace)
        let active = ResearchThread(workspaceURL: activeWorkspace)
        active.status = .running
        let sorted = ThreadStore.displaySorted([older, newer, active])
        check(sorted.map(\.id) == [active.id, newer.id, older.id], "sidebar sort active first then newest")
    }
}

private func threadStoreUniqueDestinationAvoidsFilenameCollisions() throws {
    let workspace = try makeWorkspace()
    let papers = workspace.appendingPathComponent("references/papers", isDirectory: true)
    try FileManager.default.createDirectory(at: papers, withIntermediateDirectories: true)
    try "one".write(
        to: papers.appendingPathComponent("paper.pdf"),
        atomically: true,
        encoding: .utf8
    )

    let destination = ThreadStore.uniqueDestination(for: "paper.pdf", in: papers)
    check(destination.lastPathComponent == "paper-2.pdf", "duplicate paper filenames get a suffix")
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
    check(!artifact.isCompactVisible, "individual file rows are hidden from Activity mode")
    check(artifact.isDetailedVisible, "individual file rows remain visible in Details mode")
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

private func analysisLanguageDecoding() throws {
    let decoder = JSONDecoder()
    let r = try decoder.decode(AnalysisLanguage.self, from: #""r""#.data(using: .utf8)!)
    let legacyR = try decoder.decode(AnalysisLanguage.self, from: #""R""#.data(using: .utf8)!)
    let python = try decoder.decode(AnalysisLanguage.self, from: #""python""#.data(using: .utf8)!)

    check(r == .r, "analysis language decodes r")
    check(legacyR == .r, "analysis language decodes legacy R")
    check(python == .python, "analysis language decodes python")
    check(AnalysisLanguage.r.displayName == "R", "analysis language R display name")
    check(AnalysisLanguage.python.displayName == "Python", "analysis language Python display name")
}

private func threadDiskStateDecodesAnalysisLanguage() throws {
    let json = """
    {
      "workspace_path": "/tmp/ws",
      "budget_mode": "fast-and-dirty",
      "analysis_language": "Python",
      "status": "idle",
      "stages_completed": []
    }
    """.data(using: .utf8)!

    let state = try JSONDecoder().decode(ThreadDiskState.self, from: json)

    check(state.analysisLanguage == .python, "thread disk state decodes analysis language")
}

private func appSettingsFirstLaunchDefaults() throws {
    let suiteName = "AutoResearchTests.\(UUID().uuidString)"
    guard let defaults = UserDefaults(suiteName: suiteName) else {
        throw NSError(domain: "AutoResearchTests", code: 1)
    }
    defaults.removePersistentDomain(forName: suiteName)
    defer { defaults.removePersistentDomain(forName: suiteName) }

    MainActor.assumeIsolated {
        let settings = AppSettings(defaults: defaults)
        check(settings.defaultAuthor == "auto-research agent", "first-launch author default")
        check(settings.defaultInstitution == "auto-research", "first-launch institution default")
    }
}

private func budgetModeSummaries() {
    let low = BudgetMode.fastAndDirty.summary
    check(BudgetMode.fastAndDirty.tagline == "Focused lit review, shortest review loop", "low effort tagline")
    check(low.librarians == "3 lit-review librarians", "low effort librarian count")
    check(
        low.litReviewPlan == "Top journals, then backward/forward citation chains from ~3 anchor papers",
        "low effort lit-review plan"
    )
    check(low.qaRounds == "1 review-revise round", "low effort review round count")
    check(low.rigor == "Lean reasoning profile for all workflow calls", "low effort model summary")
    check(low.cost == "~$12–$30", "low effort cost estimate")

    let medium = BudgetMode.caffeinatedPostDoc.summary
    check(
        BudgetMode.caffeinatedPostDoc.tagline == "Working-paper run with deeper analysis and drafting",
        "medium effort tagline"
    )
    check(medium.librarians == "4 lit-review librarians", "medium effort librarian count")
    check(
        medium.litReviewPlan == "Top journals + NBER/SSRN/IZA, then backward/forward citation chains from ~5 anchor papers",
        "medium effort lit-review plan"
    )
    check(medium.qaRounds == "2 review-revise rounds", "medium effort review round count")
    check(
        medium.rigor == "Deeper reasoning for data analysis and drafting; standard profile elsewhere",
        "medium effort model summary"
    )
    check(medium.cost == "~$18–$50", "medium effort cost estimate")

    let high = BudgetMode.tenureTrackProfessor.summary
    check(
        BudgetMode.tenureTrackProfessor.tagline == "Full research run with deeper reasoning throughout",
        "high effort tagline"
    )
    check(high.librarians == "5 lit-review librarians", "high effort librarian count")
    check(
        high.litReviewPlan == "Top journals + NBER/SSRN/IZA + secondary/adjacent journals, then citation chains from ~7 anchor papers",
        "high effort lit-review plan"
    )
    check(high.qaRounds == "3 review-revise rounds", "high effort review round count")
    check(high.rigor == "Deeper reasoning profile for all workflow calls", "high effort model summary")
    check(high.cost == "~$30–$85+", "high effort cost estimate")

    let forbidden = ["Sonnet", "Opus", "Claude", "OpenAI", "Codex", "Anthropic"]
    for mode in BudgetMode.allCases {
        for term in forbidden {
            check(!mode.tagline.contains(term), "\(mode.rawValue) tagline is provider agnostic")
            check(!mode.summary.rigor.contains(term), "\(mode.rawValue) rigor is provider agnostic")
        }
    }
}

private func stageCatalogResolution() {
    // Canonical name resolves
    let dataFinder = StageCatalog.info(for: "data_finder")
    check(dataFinder?.key == "data_finder", "canonical key resolves")
    check(dataFinder?.displayName == "Data Finder", "data_finder display name")
    check(
        StageCatalog.activityInfo(for: "review_paper_r1")?.key == "manuscript_review_loop",
        "review_paper_r1 maps to manuscript review loop for activity grouping"
    )
    check(
        StageCatalog.activityInfo(for: "proofread_initial")?.key == "proofread_revise",
        "proofread_initial maps to proofread/revise for activity grouping"
    )
    check(
        StageCatalog.activityInfo(for: "r_review_summary")?.key == "analysis_loop",
        "r_review_summary maps to analysis loop for activity grouping"
    )
    check(
        StageCatalog.activityInfo(for: "analysis_review_summary")?.key == "analysis_loop",
        "analysis_review_summary maps to analysis loop for activity grouping"
    )
    check(
        StageCatalog.activityInfo(for: "data_selection")?.key == "data_finder",
        "data_selection maps to data finder for activity grouping"
    )
    check(
        StageCatalog.activityInfo(for: "ingest:batch_1")?.key == "ingest",
        "ingest batch sub-stage maps to ingest for activity grouping"
    )
    for name in [
        "render_pdf",
        "proofread_final",
        "revise_proofread_final",
        "validate_bib",
        "final_polish_latex_compile_initial",
        "final_polish_latex_compile_r1",
        "final_polish_latex_repair_r1",
    ] {
        check(
            StageCatalog.activityInfo(for: name)?.key == "final_polish",
            "\(name) maps to final polish for activity grouping"
        )
    }
    check(
        StageCatalog.displayName(forInvocation: "analysis_r1") == "Analysis round 1",
        "analysis invocation display name"
    )
    check(
        StageCatalog.displayName(forInvocation: "review_r_r1") == "R review round 1",
        "R review invocation display name"
    )
    check(
        StageCatalog.displayName(forInvocation: "review_py_r1") == "Python review round 1",
        "Python review invocation display name"
    )
    check(
        StageCatalog.displayName(forInvocation: "review_paper_r2") == "Manuscript review round 2",
        "paper review invocation display name"
    )
    check(
        StageCatalog.displayName(forInvocation: "quality_gate_r2") == "Quality gate round 2",
        "quality gate invocation display name"
    )
    check(
        StageCatalog.displayName(forInvocation: "final_polish_latex_compile_r1") == "LaTeX compile",
        "latex compile invocation display name"
    )
    check(
        StageCatalog.displayName(forInvocation: "final_polish_latex_repair_r1") == "LaTeX repair round 1",
        "latex repair invocation display name"
    )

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
        "data_finder", "data_resolver", "analysis_loop", "draft", "proofread_revise",
        "manuscript_review_loop", "final_polish", "report",
    ]
    let actual = StageCatalog.all.map(\.key)
    check(actual == expectedOrder, "StageCatalog order mirrors orchestrator.STAGES")

    // lit_review must come BEFORE data_finder (the user's bug report depended on this).
    let litIdx = StageCatalog.all.firstIndex { $0.key == "lit_review" }!
    let dataIdx = StageCatalog.all.firstIndex { $0.key == "data_finder" }!
    check(litIdx < dataIdx, "lit_review precedes data_finder")
}

private func stageWindowModelDerivation() {
    let runningEvents = [
        EngineEvent(
            type: "stage_end",
            ts: "2026-01-01T00:00:10+00:00",
            data: ["stage": AnyCodable("spec_seed"), "duration_s": AnyCodable(10.0)]
        ),
        EngineEvent(
            type: "stage_start",
            ts: "2026-01-01T00:01:00+00:00",
            data: ["stage": AnyCodable("lit_review")]
        ),
    ]
    let fallback = ISO8601DateFormatter.autoResearch.date(fromAutoResearch: "2026-01-01T00:02:00+00:00")
    let running = StageWindowModel.build(
        status: .running,
        currentStage: "lit_review",
        stagesCompleted: ["ingest", "topic_seed", "spec_seed"],
        events: runningEvents,
        fallbackStartedAt: fallback,
        runningElapsedSeconds: 125
    )
    check(running.previous?.title == "Seed Spec", "stage window previous stage")
    check(running.current.title == "Lit Review", "stage window current stage")
    check(running.current.status == .running, "stage window current running")
    check(
        running.current.startedAt == ISO8601DateFormatter.autoResearch.date(fromAutoResearch: "2026-01-01T00:01:00+00:00"),
        "stage window uses stage_start timestamp over fallback"
    )
    check(running.current.runningElapsedSeconds == 125, "stage window carries sidecar elapsed seconds")
    check(running.next?.title == "Research Design", "stage window next stage")

    let idle = StageWindowModel.build(status: .idle, currentStage: nil, stagesCompleted: [], events: [])
    check(idle.current.title == "Ready", "idle window current ready")
    check(idle.next?.title == "Ingest", "idle window next ingest")

    let paused = StageWindowModel.build(status: .paused, currentStage: nil, stagesCompleted: ["ingest"], events: [])
    check(paused.current.title == "Find Topic", "paused window selects next resumable stage")

    let failed = StageWindowModel.build(status: .failed, currentStage: nil, stagesCompleted: ["ingest"], events: [])
    check(failed.current.status == .failed, "failed window marks resumable stage failed")

    let done = StageWindowModel.build(
        status: .done,
        currentStage: nil,
        stagesCompleted: StageCatalog.all.map(\.key),
        events: []
    )
    check(done.current.title == "Complete", "done window current complete")
    check(done.next == nil, "done window has no next stage")
}

private func eventActivityGrouping() {
    let events = [
        EngineEvent(type: "engine_start", ts: "2026-01-01T00:00:00+00:00", data: [:]),
        EngineEvent(
            type: "stage_start",
            ts: "2026-01-01T00:00:01+00:00",
            data: ["stage": AnyCodable("lit_review")]
        ),
        EngineEvent(
            type: "artifact_summary",
            ts: "2026-01-01T00:00:02+00:00",
            data: [
                "stage": AnyCodable("lit_review"),
                "created_count": AnyCodable(1),
                "latest_path": AnyCodable("quality_reports/lit_review.md"),
                "summary_path": AnyCodable("quality_reports/sidecars/artifact_summary_lit_review.json"),
            ]
        ),
        EngineEvent(
            type: "file_created",
            ts: "2026-01-01T00:00:02+00:00",
            data: ["stage": AnyCodable("lit_review"), "path": AnyCodable("quality_reports/hidden.md")]
        ),
        EngineEvent(
            type: "claude_call_finished",
            ts: "2026-01-01T00:00:02+00:00",
            data: [
                "stage": AnyCodable("lit_review"),
                "cost_usd": AnyCodable(0.25),
                "tool_calls": AnyCodable(3),
            ]
        ),
        EngineEvent(
            type: "cost_forecast",
            ts: "2026-01-01T00:00:02+00:00",
            data: [
                "actual_cost_usd": AnyCodable(12.0),
                "projected_total_usd_mid": AnyCodable(20.0),
            ]
        ),
        EngineEvent(
            type: "claude_call_finished",
            ts: "2026-01-01T00:00:02+00:00",
            data: [
                "stage": AnyCodable("review_paper_r1"),
                "cost_usd": AnyCodable(0.5),
                "tool_calls": AnyCodable(2),
            ]
        ),
        EngineEvent(
            type: "claude_call_finished",
            ts: "2026-01-01T00:00:02+00:00",
            data: [
                "stage": AnyCodable("r_review_summary"),
                "cost_usd": AnyCodable(0.125),
            ]
        ),
        EngineEvent(
            type: "artifact_summary",
            ts: "2026-01-01T00:00:02+00:00",
            data: [
                "stage": AnyCodable("data_selection"),
                "created_count": AnyCodable(1),
                "latest_path": AnyCodable("quality_reports/data_selection_topic.json"),
                "summary_path": AnyCodable("quality_reports/sidecars/artifact_summary_data_selection.json"),
            ]
        ),
        EngineEvent(
            type: "stage_start",
            ts: "2026-01-01T00:00:02+00:00",
            data: ["stage": AnyCodable("render_pdf")]
        ),
        EngineEvent(
            type: "stage_degraded",
            ts: "2026-01-01T00:00:02+00:00",
            data: [
                "stage": AnyCodable("final_polish_latex_compile_initial"),
                "degradation_reason": AnyCodable("pdf_compile_failed"),
            ]
        ),
        EngineEvent(
            type: "claude_call_finished",
            ts: "2026-01-01T00:00:02+00:00",
            data: [
                "stage": AnyCodable("final_polish_latex_repair_r1"),
                "cost_usd": AnyCodable(0.75),
            ]
        ),
        EngineEvent(
            type: "stage_end",
            ts: "2026-01-01T00:00:03+00:00",
            data: ["stage": AnyCodable("lit_review"), "duration_s": AnyCodable(2.0)]
        ),
        EngineEvent(
            type: "error",
            ts: "2026-01-01T00:00:04+00:00",
            data: ["fatal": AnyCodable(true), "message": AnyCodable("boom")]
        ),
    ]
    let groups = EventActivityGroup.build(events: events, currentStage: nil)
    check(EventListSnapshot.empty.events.isEmpty, "event list snapshot empty has no events")
    check(groups.contains(where: { $0.id == "run" }), "activity groups include run")
    let stage = groups.first { $0.stageKey == "lit_review" }
    check(stage?.events.count == 4, "activity groups collapse stage rows")
    check(
        stage?.artifactPaths == [
            "quality_reports/sidecars/artifact_summary_lit_review.json",
        ],
        "activity groups keep artifact summary sidecars"
    )
    check(stage?.facts.contains("1 created") == true, "activity groups summarize live file counts")
    check(stage?.costUSD == 0.25, "activity groups keep claude costs")
    check(stage?.toolCalls == 3, "activity groups keep tool counts")
    let review = groups.first { $0.stageKey == "manuscript_review_loop" }
    check(review?.costUSD == 0.5, "activity groups map loop sub-stage costs")
    let analysis = groups.first { $0.stageKey == "analysis_loop" }
    check(analysis?.costUSD == 0.125, "activity groups map R review summaries")
    let dataFinder = groups.first { $0.stageKey == "data_finder" }
    check(
        dataFinder?.artifactPaths == ["quality_reports/sidecars/artifact_summary_data_selection.json"],
        "activity groups map data selection artifacts"
    )
    let finalPolish = groups.first { $0.stageKey == "final_polish" }
    check(finalPolish?.events.count == 3, "render and latex repair events group under final polish")
    check(finalPolish?.costUSD == 0.75, "final polish group keeps latex repair cost")
    let liveArtifacts = LiveArtifactDisk(
        schemaVersion: 1,
        active: true,
        stage: "analysis_loop",
        updatedAt: ISO8601DateFormatter.autoResearch.string(from: Date()),
        createdCount: 2,
        modifiedCount: 4,
        latestPath: "output/analysis/results.rds",
        latestChange: "modified",
        recentFiles: [
            LiveArtifactFile(
                path: "output/analysis/results.rds",
                change: "modified",
                sizeBytes: 123,
                extensionName: "rds"
            ),
        ]
    )
    let liveGroups = EventActivityGroup.build(
        events: events,
        currentStage: "analysis_loop",
        liveArtifacts: liveArtifacts
    )
    let liveAnalysis = liveGroups.first { $0.stageKey == "analysis_loop" }
    check(liveAnalysis?.statusText == "Writing files", "live artifact status marks current stage as writing files")
    check(liveAnalysis?.facts.contains("2 created · 4 modified") == true, "live artifacts contribute stage facts")
    let run = groups.first { $0.id == "run" }
    check(run?.costUSD == 0, "activity groups do not sum forecast snapshots as run cost")
    check(groups.contains(where: { $0.id == "other" }) == false, "known implementation sub-stages do not create other group")
    check(groups.contains(where: { if case .error(let fatal) = $0.kind { return fatal } else { return false } }), "fatal error remains standalone")
    let snapshot = EventListSnapshot.build(
        events: events,
        liveArtifacts: liveArtifacts,
        currentStage: "analysis_loop",
        workspaceURL: URL(fileURLWithPath: NSTemporaryDirectory(), isDirectory: true)
    )
    check(snapshot.activityGroups.count == liveGroups.count, "event list snapshot precomputes activity groups")
    check(snapshot.countText(for: .compact).contains("groups"), "event list snapshot provides compact count text")
    check(snapshot.filteredEvents(for: .raw).count == events.count, "event list snapshot filters raw events")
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
    check(progress.oneLineSummary.contains("Data Finder"), "progress summary mentions stage")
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
    check(retry.oneLineSummary.contains("Data Finder"), "retry summary uses display stage name")

    // EventDisplayKind classifies mid-call events distinctly
    check(EventDisplayKind.classify(toolCall) == .midCall, "tool_call classified as midCall")
    check(EventDisplayKind.classify(progress) == .midCall, "progress classified as midCall")
    check(!toolCall.isCompactVisible, "tool_call hidden in compact filter")
    check(!toolCall.isDetailedVisible, "tool_call hidden in detailed filter")
    check(progress.oneLineSummary.contains("Data Finder"), "progress summary uses display stage name")
    let historicalForecast = EngineEvent(
        type: "cost_forecast",
        ts: "2026-01-01T00:00:00+00:00",
        data: ["actual_cost_usd": AnyCodable(1.0)]
    )
    check(!historicalForecast.isCompactVisible, "historical cost_forecast hidden in compact filter")
    check(!historicalForecast.isDetailedVisible, "historical cost_forecast hidden in detailed filter")
    let activity = EngineEvent(
        type: "artifact_activity",
        ts: "2026-01-01T00:00:00+00:00",
        data: [
            "stage": AnyCodable("analysis_loop"),
            "created_count": AnyCodable(2),
            "modified_count": AnyCodable(1),
            "latest_path": AnyCodable("scripts/R/01_prepare.R"),
            "recent_files": AnyCodable([
                ["path": "scripts/R/01_prepare.R", "change": "created"],
            ]),
        ]
    )
    check(activity.isCompactVisible, "artifact_activity visible in Activity mode")
    check(activity.oneLineSummary.contains("2 created"), "artifact_activity summary includes created count")
    check(activity.oneLineSummary.contains("scripts/R/01_prepare.R"), "artifact_activity summary includes latest path")
    let artifactSummary = EngineEvent(
        type: "artifact_summary",
        ts: "2026-01-01T00:00:00+00:00",
        data: [
            "stage": AnyCodable("analysis_loop"),
            "created_count": AnyCodable(3),
            "modified_count": AnyCodable(4),
            "latest_path": AnyCodable("quality_reports/sidecars/analysis_manifest.json"),
            "summary_path": AnyCodable("quality_reports/sidecars/artifact_summary_analysis_loop.json"),
        ]
    )
    check(artifactSummary.isCompactVisible, "artifact_summary visible in Activity mode")
    check(artifactSummary.artifactSummaryPath == "quality_reports/sidecars/artifact_summary_analysis_loop.json", "artifact_summary path accessor")
    check(artifactSummary.oneLineSummary.contains("Files written"), "artifact_summary uses completed wording")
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
    check(finished.oneLineSummary.contains("completed"), "successful claude finish says completed")
    let failed = EngineEvent(
        type: "claude_call_finished",
        ts: "2026-01-01T00:00:00+00:00",
        data: [
            "stage": AnyCodable("analysis_r1"),
            "duration_s": AnyCodable(740.0),
            "cost_usd": AnyCodable(0.0),
            "tool_calls": AnyCodable(8),
            "exit_code": AnyCodable(-1),
            "timed_out": AnyCodable(true),
            "transient_class": AnyCodable("idle_timeout_local"),
            "timeout_kind": AnyCodable("idle_timeout_local"),
            "silent_for_s": AnyCodable(1800.0),
            "last_stream_at": AnyCodable("2026-01-01T00:00:00+00:00"),
            "last_tool_name": AnyCodable("Task"),
        ]
    )
    check(failed.oneLineSummary.contains("timed out"), "timed out claude finish says timed out")
    check(failed.oneLineSummary.contains("no CLI output for 30m"), "local idle timeout explains CLI silence")
    check(!failed.oneLineSummary.contains("finished"), "failed claude finish does not imply success")
    check(failed.oneLineSummary.contains("Analysis round 1"), "failed claude finish uses invocation label")
    check(failed.timeoutKind == "idle_timeout_local", "timeout kind accessor")
    check(failed.silentForSeconds == 1800, "silent duration accessor")
    let stageRetry = EngineEvent(
        type: "stage_retrying",
        ts: "2026-01-01T00:00:00+00:00",
        data: [
            "stage": AnyCodable("data_finder"),
            "reason": AnyCodable("missing_data_artifacts"),
            "next_backoff_s": AnyCodable(30.0),
        ]
    )
    check(stageRetry.isCompactVisible, "stage_retrying visible in Activity mode")
    check(stageRetry.oneLineSummary.contains("Retrying Data Finder"), "stage_retrying summary uses stage name")
    for type in ["stage_recovered", "artifact_salvaged", "checkpoint_reused", "plugin_prompt_warning"] {
        let event = EngineEvent(
            type: type,
            ts: "2026-01-01T00:00:00+00:00",
            data: ["stage": AnyCodable("lit_review"), "message": AnyCodable("message")]
        )
        check(event.isCompactVisible, "\(type) visible in Activity mode")
    }
    let recoveredRevision = EngineEvent(
        type: "stage_recovered",
        ts: "2026-01-01T00:00:00+00:00",
        data: [
            "stage": AnyCodable("revise_paper_r1"),
            "reason": AnyCodable("revision_summary_recovered_from_manuscript_changes"),
        ]
    )
    check(recoveredRevision.oneLineSummary.contains("Recovered revision summary"), "recovered revision wording")
    let qualityGateFallback = EngineEvent(
        type: "stage_recovered",
        ts: "2026-01-01T00:00:00+00:00",
        data: [
            "stage": AnyCodable("manuscript_review_loop"),
            "reason": AnyCodable("review_report_missing_using_quality_gate"),
        ]
    )
    check(qualityGateFallback.oneLineSummary.contains("using quality gate as fallback"), "quality gate fallback wording")
}

private func threadDecodesManuscriptPdfPath() throws {
    let workspace = try makeWorkspace()
    try writeState(
        workspace,
        """
        {
          "workspace_path": "\(workspace.path)",
          "budget_mode": "fast-and-dirty",
          "provider_mode": "claude_code_cli",
          "status": "done",
          "stages_completed": [],
          "manuscript_path": "manuscripts/draft.tex",
          "manuscript_pdf_path": "manuscripts/draft.pdf"
        }
        """
    )
    let disk = ThreadDiskState.load(from: workspace)
    check(disk?.manuscriptPath == "manuscripts/draft.tex", "manuscript_path decodes")
    check(disk?.manuscriptPdfPath == "manuscripts/draft.pdf", "manuscript_pdf_path decodes")

    MainActor.assumeIsolated {
        let thread = ResearchThread(workspaceURL: workspace)
        check(thread.manuscriptPath == "manuscripts/draft.tex", "thread sees manuscript_path")
        check(thread.manuscriptPdfPath == "manuscripts/draft.pdf", "thread sees manuscript_pdf_path")
    }
}

private func threadPrefersExistingSiblingPdfForOldRuns() throws {
    let workspace = try makeWorkspace()
    let manuscripts = workspace.appendingPathComponent("manuscripts", isDirectory: true)
    try FileManager.default.createDirectory(at: manuscripts, withIntermediateDirectories: true)
    let tex = manuscripts.appendingPathComponent("draft.tex")
    let pdf = manuscripts.appendingPathComponent("draft.pdf")
    try "\\documentclass{article}".write(to: tex, atomically: true, encoding: .utf8)
    try "%PDF-1.4".write(to: pdf, atomically: true, encoding: .utf8)
    try writeState(
        workspace,
        """
        {
          "workspace_path": "\(workspace.path)",
          "budget_mode": "fast-and-dirty",
          "provider_mode": "claude_code_cli",
          "status": "done",
          "stages_completed": [],
          "manuscript_path": "manuscripts/draft.tex",
          "manuscript_pdf_path": null
        }
        """
    )

    MainActor.assumeIsolated {
        let thread = ResearchThread(workspaceURL: workspace)
        check(thread.preferredManuscriptURL()?.path == pdf.path, "old run opens sibling manuscript PDF")
    }
}

private func threadUsesExplicitManuscriptPdfPathFirst() throws {
    let workspace = try makeWorkspace()
    let manuscripts = workspace.appendingPathComponent("manuscripts", isDirectory: true)
    try FileManager.default.createDirectory(at: manuscripts, withIntermediateDirectories: true)
    let tex = manuscripts.appendingPathComponent("draft.tex")
    let siblingPDF = manuscripts.appendingPathComponent("draft.pdf")
    let finalPDF = manuscripts.appendingPathComponent("final.pdf")
    try "\\documentclass{article}".write(to: tex, atomically: true, encoding: .utf8)
    try "%PDF draft".write(to: siblingPDF, atomically: true, encoding: .utf8)
    try "%PDF final".write(to: finalPDF, atomically: true, encoding: .utf8)
    try writeState(
        workspace,
        """
        {
          "workspace_path": "\(workspace.path)",
          "budget_mode": "fast-and-dirty",
          "provider_mode": "claude_code_cli",
          "status": "done",
          "stages_completed": [],
          "manuscript_path": "manuscripts/draft.tex",
          "manuscript_pdf_path": "manuscripts/final.pdf"
        }
        """
    )

    MainActor.assumeIsolated {
        let thread = ResearchThread(workspaceURL: workspace)
        check(thread.preferredManuscriptURL()?.path == finalPDF.path, "explicit manuscript_pdf_path wins")
    }
}


private func qaIterationGroupsUnderManuscriptReviewLoop() {
    // qa_iteration events now carry stage="manuscript_review_loop" so they show
    // up under the Manuscript Review Loop card instead of the generic
    // "Other Events" bucket.
    let events = [
        EngineEvent(
            type: "qa_iteration",
            ts: "2026-01-01T00:00:00+00:00",
            data: [
                "stage": AnyCodable("manuscript_review_loop"),
                "round": AnyCodable(1),
                "score": AnyCodable(85),
                "fatal_flaws": AnyCodable(0),
                "threshold": AnyCodable(90),
            ]
        ),
    ]
    let groups = EventActivityGroup.build(events: events, currentStage: nil)
    let review = groups.first { $0.stageKey == "manuscript_review_loop" }
    check(review != nil, "qa_iteration with manuscript_review_loop stage lands in the manuscript-review group")
    check(
        groups.contains(where: { $0.id == "other" }) == false,
        "qa_iteration no longer falls into the generic Other Events bucket"
    )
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

private func providerModeDecodingAndEventLabels() throws {
    let workspace = try makeWorkspace()
    try writeState(
        workspace,
        """
        {
          "workspace_path": "\(workspace.path)",
          "budget_mode": "fast-and-dirty",
          "provider_mode": "openai_api",
          "status": "idle",
          "stages_completed": []
        }
        """
    )
    let disk = ThreadDiskState.load(from: workspace)
    check(disk?.providerMode == .openAIAPI, "provider mode decodes from state")

    MainActor.assumeIsolated {
        let thread = ResearchThread(workspaceURL: workspace)
        check(thread.providerMode == .openAIAPI, "thread applies provider mode")
    }

    let event = EngineEvent(
        type: "claude_call_started",
        ts: "2026-01-01T00:00:00+00:00",
        data: [
            "stage": AnyCodable("lit_review"),
            "provider_label": AnyCodable("OpenAI API"),
            "model": AnyCodable("gpt-5.5"),
        ]
    )
    check(event.providerLabel == "OpenAI API", "provider label accessor")
    check(event.oneLineSummary.contains("OpenAI API attempt started"), "event summary uses provider label")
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
