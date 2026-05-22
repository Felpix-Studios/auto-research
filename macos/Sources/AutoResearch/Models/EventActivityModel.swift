import Foundation

enum EventActivityGroupKind: Equatable {
    case run
    case stage
    case userInput
    case error(fatal: Bool)
    case artifact
    case other
}

struct EventActivityGroup: Identifiable, Equatable {
    let id: String
    var title: String
    var kind: EventActivityGroupKind
    var stageKey: String?
    var isCurrentStage: Bool = false
    var events: [EngineEvent]
    var liveArtifacts: LiveArtifactDisk? = nil
    var precomputedFacts: [String] = []
    var precomputedArtifactPaths: [String] = []
    var precomputedTracePathCount: Int = 0

    var latestEvent: EngineEvent? {
        events.last
    }

    var statusText: String {
        switch kind {
        case .error(let fatal):
            return fatal ? "Fatal error" : "Issue"
        case .run:
            if let done = events.last(where: { $0.type == "engine_done" }) {
                return done.status ?? "Done"
            }
            if events.contains(where: { $0.type == "engine_start" }) {
                return "Running"
            }
            return "Run"
        case .stage:
            if events.contains(where: { $0.type == "error" && $0.fatal == true }) {
                return "Failed"
            }
            if latestEvent?.type == "stage_retrying" || latestEvent?.type == "claude_retry" {
                return "Retrying"
            }
            if liveArtifacts != nil || latestEvent?.type == "artifact_activity", isCurrentStage {
                return "Writing files"
            }
            if ["stage_recovered", "artifact_salvaged", "checkpoint_reused"].contains(latestEvent?.type ?? "") {
                return "Recovered"
            }
            if isCurrentStage {
                return "Running"
            }
            if events.contains(where: { $0.type == "stage_end" }) {
                return "Done"
            }
            if events.contains(where: { $0.type == "stage_start" }) {
                return "Running"
            }
            return "Updated"
        case .userInput:
            return "Input"
        case .artifact:
            return "Files"
        case .other:
            return "Event"
        }
    }

    var durationSeconds: Double? {
        events.reversed().first { $0.durationSeconds != nil }?.durationSeconds
    }

    var costUSD: Double {
        events.reduce(0) { partial, event in
            guard event.type == "claude_done" || event.type == "claude_call_finished" else {
                return partial
            }
            return partial + (event.costUSD ?? 0)
        }
    }

    var toolCalls: Int {
        events.reduce(0) { $0 + ($1.toolCallsCount ?? 0) }
    }

    var artifactPaths: [String] {
        if !precomputedArtifactPaths.isEmpty {
            return precomputedArtifactPaths
        }
        var paths: [String] = []
        for event in events {
            if let path = event.artifactPath, !path.isEmpty {
                paths.append(path)
            }
            paths.append(contentsOf: event.recentArtifactPaths.filter { !$0.isEmpty })
            if let path = event.sidecarPath, !path.isEmpty {
                paths.append(path)
            }
            if let path = event.artifactSummaryPath, !path.isEmpty {
                paths.append(path)
            }
            paths.append(contentsOf: event.outputFiles.filter { !$0.isEmpty })
        }
        return Self.dedupe(paths)
    }

    var tracePathCount: Int {
        if precomputedTracePathCount > 0 {
            return precomputedTracePathCount
        }
        var paths: [String] = []
        for event in events {
            for path in [
                event.promptPath,
                event.tracePath,
                event.streamPath,
                event.assistantTextPath,
                event.resultTextPath,
            ] {
                if let path, !path.isEmpty {
                    paths.append(path)
                }
            }
        }
        return Self.dedupe(paths).count
    }

    var facts: [String] {
        if !precomputedFacts.isEmpty {
            return precomputedFacts
        }
        var out: [String] = []
        if let durationSeconds {
            out.append(formatStageDuration(durationSeconds))
        }
        if costUSD > 0 {
            let label = events.contains { $0.costKind == "api_rate_estimate" }
                ? String(format: "~$%.4f API-rate", costUSD)
                : String(format: "$%.4f", costUSD)
            out.append(label)
        }
        if toolCalls > 0 {
            out.append("\(toolCalls) tools")
        }
        let retries = events.filter { $0.type == "claude_retry" || $0.type == "stage_retrying" }.count
        if retries > 0 {
            out.append("\(retries) \(retries == 1 ? "retry" : "retries")")
        }
        if artifactCreatedTotal > 0 || artifactModifiedTotal > 0 {
            var fileParts: [String] = []
            if artifactCreatedTotal > 0 {
                fileParts.append("\(artifactCreatedTotal) created")
            }
            if artifactModifiedTotal > 0 {
                fileParts.append("\(artifactModifiedTotal) modified")
            }
            out.append(fileParts.joined(separator: " · "))
        }
        let artifacts = artifactPaths
        if artifacts.count == 1, let path = artifacts.first {
            out.append(Self.compactPathLabel(path))
        } else if artifacts.count > 1 {
            out.append("\(artifacts.count) files")
        }
        return out
    }

    private var artifactCreatedTotal: Int {
        events.reversed().first { $0.type == "artifact_activity" || $0.type == "artifact_summary" }?.totalCreatedCount
            ?? events.reversed().first { $0.type == "artifact_summary" }?.createdCount
            ?? events.reduce(0) { $0 + ($1.createdCount ?? 0) }
    }

    private var artifactModifiedTotal: Int {
        events.reversed().first { $0.type == "artifact_activity" || $0.type == "artifact_summary" }?.totalModifiedCount
            ?? events.reversed().first { $0.type == "artifact_summary" }?.modifiedCount
            ?? events.reduce(0) { $0 + ($1.modifiedCount ?? 0) }
    }

    static func build(
        events: [EngineEvent],
        currentStage: String?,
        liveArtifacts: LiveArtifactDisk? = nil
    ) -> [EventActivityGroup] {
        var groupsByID: [String: EventActivityGroup] = [:]
        var order: [String] = []
        let currentStageKey = currentStage.flatMap(StageCatalog.info(for:))?.key
        let liveArtifactsStageKey = liveArtifacts?.stage.flatMap(StageCatalog.info(for:))?.key
        func append(_ event: EngineEvent, to id: String, make: () -> EventActivityGroup) {
            if groupsByID[id] == nil {
                groupsByID[id] = make()
                order.append(id)
            }
            groupsByID[id]?.events.append(event)
        }

        for event in events.filter({ $0.isCompactVisible || Self.isActivityMetricEvent($0) }) {
            if event.type == "error" {
                let fatal = event.fatal ?? false
                let id = "error-\(event.id.uuidString)"
                append(event, to: id) {
                    EventActivityGroup(
                        id: id,
                        title: fatal ? "Fatal Error" : "Error",
                        kind: .error(fatal: fatal),
                        stageKey: event.stage.flatMap(StageCatalog.activityInfo(for:))?.key,
                        events: []
                    )
                }
                continue
            }

            if Self.isUserInput(event) {
                append(event, to: "user-input") {
                    EventActivityGroup(
                        id: "user-input",
                        title: "User Input",
                        kind: .userInput,
                        stageKey: nil,
                        events: []
                    )
                }
                continue
            }

            if let stage = event.stage.flatMap(StageCatalog.activityInfo(for:)) {
                let id = "stage-\(stage.key)"
                append(event, to: id) {
                    EventActivityGroup(
                        id: id,
                        title: stage.displayName,
                        kind: .stage,
                        stageKey: stage.key,
                        isCurrentStage: stage.key == currentStageKey,
                        events: []
                    )
                }
                continue
            }

            if Self.isRecoveryEvent(event) {
                append(event, to: "recovery") {
                    EventActivityGroup(
                        id: "recovery",
                        title: "Recovery",
                        kind: .other,
                        stageKey: nil,
                        events: []
                    )
                }
                continue
            }

            if EventDisplayKind.classify(event) == .artifact {
                append(event, to: "artifacts") {
                    EventActivityGroup(
                        id: "artifacts",
                        title: "Artifacts",
                        kind: .artifact,
                        stageKey: nil,
                        events: []
                    )
                }
                continue
            }

            let id = Self.isRunEvent(event) ? "run" : "other"
            append(event, to: id) {
                EventActivityGroup(
                    id: id,
                    title: id == "run" ? "Run" : "Other Events",
                    kind: id == "run" ? .run : .other,
                    stageKey: nil,
                    events: []
                )
            }
        }

        if let liveArtifacts,
           let key = liveArtifactsStageKey ?? currentStageKey,
           let stage = StageCatalog.all.first(where: { $0.key == key })
        {
            let id = "stage-\(stage.key)"
            if groupsByID[id] == nil {
                groupsByID[id] = EventActivityGroup(
                    id: id,
                    title: stage.displayName,
                    kind: .stage,
                    stageKey: stage.key,
                    isCurrentStage: stage.key == currentStageKey,
                    events: []
                )
                order.append(id)
            }
            groupsByID[id]?.liveArtifacts = liveArtifacts
        }

        return order.compactMap { id in
            guard var group = groupsByID[id] else { return nil }
            group.precomputeDerivedFields()
            return group
        }
    }

    mutating private func precomputeDerivedFields() {
        precomputedArtifactPaths = Self.dedupe(Self.collectArtifactPaths(events: events, liveArtifacts: liveArtifacts))
        precomputedTracePathCount = Self.dedupe(Self.collectTracePaths(events: events)).count
        precomputedFacts = Self.computeFacts(
            events: events,
            artifactPaths: precomputedArtifactPaths,
            liveArtifacts: liveArtifacts
        )
    }

    static func compactPathLabel(_ path: String) -> String {
        let normalized = path.replacingOccurrences(of: "\\", with: "/")
        let parts = normalized.split(separator: "/").map(String.init)
        guard let last = parts.last else { return path }
        if parts.count >= 2 {
            return "\(parts[parts.count - 2])/\(last)"
        }
        return last
    }

    private static func isRunEvent(_ event: EngineEvent) -> Bool {
        switch event.type {
        case "engine_start", "engine_done", "pause_requested", "pause_acknowledged",
             "cancel_requested", "info":
            return true
        default:
            return false
        }
    }

    private static func isActivityMetricEvent(_ event: EngineEvent) -> Bool {
        event.type == "claude_done" || event.type == "claude_call_finished"
    }

    private static func isUserInput(_ event: EngineEvent) -> Bool {
        switch event.type {
        case "input_queued", "user_input_applied", "attachment_queued",
             "attachment_summary_start", "attachment_summary_done", "attachment_summary_failed":
            return true
        default:
            return false
        }
    }

    private static func isRecoveryEvent(_ event: EngineEvent) -> Bool {
        switch event.type {
        case "stage_retrying", "stage_recovered", "artifact_salvaged",
             "checkpoint_reused", "plugin_prompt_warning":
            return true
        default:
            return false
        }
    }

    private static func dedupe(_ values: [String]) -> [String] {
        var seen: Set<String> = []
        return values.filter { value in
            if seen.contains(value) { return false }
            seen.insert(value)
            return true
        }
    }

    private static func collectArtifactPaths(events: [EngineEvent], liveArtifacts: LiveArtifactDisk?) -> [String] {
        var paths: [String] = []
        if let liveArtifacts {
            paths.append(contentsOf: liveArtifacts.recentFiles.map(\.path))
            if let latest = liveArtifacts.latestPath {
                paths.append(latest)
            }
        }
        for event in events {
            if let path = event.artifactPath, !path.isEmpty {
                paths.append(path)
            }
            paths.append(contentsOf: event.recentArtifactPaths.filter { !$0.isEmpty })
            if let path = event.sidecarPath, !path.isEmpty {
                paths.append(path)
            }
            if let path = event.artifactSummaryPath, !path.isEmpty {
                paths.append(path)
            }
            paths.append(contentsOf: event.outputFiles.filter { !$0.isEmpty })
        }
        return paths
    }

    private static func collectTracePaths(events: [EngineEvent]) -> [String] {
        var paths: [String] = []
        for event in events {
            for path in [
                event.promptPath,
                event.tracePath,
                event.streamPath,
                event.assistantTextPath,
                event.resultTextPath,
            ] {
                if let path, !path.isEmpty {
                    paths.append(path)
                }
            }
        }
        return paths
    }

    private static func computeFacts(
        events: [EngineEvent],
        artifactPaths: [String],
        liveArtifacts: LiveArtifactDisk?
    ) -> [String] {
        var out: [String] = []
        if let duration = events.reversed().first(where: { $0.durationSeconds != nil })?.durationSeconds {
            out.append(formatStageDuration(duration))
        }
        let cost = events.reduce(0.0) { partial, event in
            guard event.type == "claude_done" || event.type == "claude_call_finished" else {
                return partial
            }
            return partial + (event.costUSD ?? 0)
        }
        if cost > 0 {
            let label = events.contains { $0.costKind == "api_rate_estimate" }
                ? String(format: "~$%.4f API-rate", cost)
                : String(format: "$%.4f", cost)
            out.append(label)
        }
        let toolCalls = events.reduce(0) { $0 + ($1.toolCallsCount ?? 0) }
        if toolCalls > 0 {
            out.append("\(toolCalls) tools")
        }
        let retries = events.filter { $0.type == "claude_retry" || $0.type == "stage_retrying" }.count
        if retries > 0 {
            out.append("\(retries) \(retries == 1 ? "retry" : "retries")")
        }
        let artifactCounts = artifactTotals(events: events, liveArtifacts: liveArtifacts)
        if artifactCounts.created > 0 || artifactCounts.modified > 0 {
            var fileParts: [String] = []
            if artifactCounts.created > 0 {
                fileParts.append("\(artifactCounts.created) created")
            }
            if artifactCounts.modified > 0 {
                fileParts.append("\(artifactCounts.modified) modified")
            }
            out.append(fileParts.joined(separator: " · "))
        }
        if artifactPaths.count == 1, let path = artifactPaths.first {
            out.append(compactPathLabel(path))
        } else if artifactPaths.count > 1 {
            out.append("\(artifactPaths.count) files")
        }
        return out
    }

    private static func artifactTotals(
        events: [EngineEvent],
        liveArtifacts: LiveArtifactDisk?
    ) -> (created: Int, modified: Int) {
        if let liveArtifacts {
            return (liveArtifacts.createdCount, liveArtifacts.modifiedCount)
        }
        if let event = events.reversed().first(where: { $0.type == "artifact_summary" }) {
            return (event.createdCount ?? 0, event.modifiedCount ?? 0)
        }
        if let event = events.reversed().first(where: { $0.type == "artifact_activity" }) {
            return (
                event.totalCreatedCount ?? event.createdCount ?? 0,
                event.totalModifiedCount ?? event.modifiedCount ?? 0
            )
        }
        return events.reduce((created: 0, modified: 0)) { partial, event in
            (
                partial.created + (event.createdCount ?? 0),
                partial.modified + (event.modifiedCount ?? 0)
            )
        }
    }
}
