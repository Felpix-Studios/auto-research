import Foundation

struct StageWindowItem: Identifiable, Equatable {
    let id: String
    let title: String
    let status: StageStatus
    let durationSeconds: Double?
    let startedAt: Date?
    let runningElapsedSeconds: Double?
    let isSynthetic: Bool
}

struct StageWindowModel: Equatable {
    let previous: StageWindowItem?
    let current: StageWindowItem
    let next: StageWindowItem?
    let currentKey: String

    var visibleItems: [(label: String, item: StageWindowItem)] {
        var out: [(String, StageWindowItem)] = []
        if let previous {
            out.append(("Previous", previous))
        }
        out.append(("Current", current))
        if let next {
            out.append(("Next", next))
        }
        return out
    }

    static func build(
        status: ThreadStatus,
        currentStage: String?,
        stagesCompleted: [String],
        events: [EngineEvent],
        fallbackStartedAt: Date? = nil,
        runningElapsedSeconds: Double? = nil
    ) -> StageWindowModel {
        let completedKeys = Set(stagesCompleted.compactMap { StageCatalog.info(for: $0)?.key })
        let lastCompletedIndex = stagesCompleted
            .compactMap { StageCatalog.info(for: $0) }
            .compactMap { info in StageCatalog.all.firstIndex { $0.key == info.key } }
            .max()
        let currentInfo = currentStage.flatMap(StageCatalog.info(for:))

        if status == .done {
            let previous = lastCompletedIndex.flatMap { item(for: StageCatalog.all[$0], status: .completed, events: events) }
            let current = StageWindowItem(
                id: "complete",
                title: "Complete",
                status: .completed,
                durationSeconds: nil,
                startedAt: nil,
                runningElapsedSeconds: nil,
                isSynthetic: true
            )
            return StageWindowModel(previous: previous, current: current, next: nil, currentKey: current.id)
        }

        if status == .idle, currentInfo == nil, completedKeys.isEmpty {
            let current = StageWindowItem(
                id: "ready",
                title: "Ready",
                status: .pending,
                durationSeconds: nil,
                startedAt: nil,
                runningElapsedSeconds: nil,
                isSynthetic: true
            )
            let next = StageCatalog.all.first.map { item(for: $0, status: .pending, events: events) }
            return StageWindowModel(previous: nil, current: current, next: next, currentKey: current.id)
        }

        let currentIndex = resolvedCurrentIndex(
            currentInfo: currentInfo,
            lastCompletedIndex: lastCompletedIndex
        )
        let stage = StageCatalog.all[currentIndex]
        let currentStatus = displayStatus(
            for: stage,
            threadStatus: status,
            currentStage: currentStage,
            completedKeys: completedKeys
        )
        let previous = currentIndex > 0
            ? item(
                for: StageCatalog.all[currentIndex - 1],
                status: completedKeys.contains(StageCatalog.all[currentIndex - 1].key) ? .completed : .pending,
                events: events
            )
            : nil
        let current = item(
            for: stage,
            status: currentStatus,
            events: events,
            fallbackStartedAt: fallbackStartedAt,
            runningElapsedSeconds: currentStatus == .running ? runningElapsedSeconds : nil
        )
        let next = currentIndex + 1 < StageCatalog.all.count
            ? item(for: StageCatalog.all[currentIndex + 1], status: .pending, events: events)
            : nil
        return StageWindowModel(previous: previous, current: current, next: next, currentKey: current.id)
    }

    static func durationSeconds(for stage: StageInfo, events: [EngineEvent]) -> Double? {
        for event in events.reversed() {
            guard event.type == "stage_end", let name = event.stage else { continue }
            if stage.matches(name) {
                return event.durationSeconds
            }
        }
        return nil
    }

    static func startedAt(for stage: StageInfo, events: [EngineEvent]) -> Date? {
        for event in events.reversed() {
            guard event.type == "stage_start", let name = event.stage else { continue }
            if stage.matches(name) {
                return event.date
            }
        }
        return nil
    }

    private static func resolvedCurrentIndex(
        currentInfo: StageInfo?,
        lastCompletedIndex: Int?
    ) -> Int {
        if let currentInfo,
           let idx = StageCatalog.all.firstIndex(where: { $0.key == currentInfo.key })
        {
            return idx
        }
        let nextIdx = (lastCompletedIndex ?? -1) + 1
        return min(max(nextIdx, 0), max(StageCatalog.all.count - 1, 0))
    }

    private static func displayStatus(
        for stage: StageInfo,
        threadStatus: ThreadStatus,
        currentStage: String?,
        completedKeys: Set<String>
    ) -> StageStatus {
        if completedKeys.contains(stage.key), currentStage.flatMap(StageCatalog.info(for:))?.key != stage.key {
            return .completed
        }
        if let current = currentStage.flatMap(StageCatalog.info(for:)), current.key == stage.key {
            if threadStatus == .failed {
                return .failed
            }
            if threadStatus == .starting || threadStatus == .running || threadStatus == .pausing {
                return .running
            }
        }
        if threadStatus == .failed, currentStage == nil {
            return .failed
        }
        return .pending
    }

    private static func item(
        for stage: StageInfo,
        status: StageStatus,
        events: [EngineEvent],
        fallbackStartedAt: Date? = nil,
        runningElapsedSeconds: Double? = nil
    ) -> StageWindowItem {
        let startedAt = startedAt(for: stage, events: events) ?? fallbackStartedAt
        return StageWindowItem(
            id: stage.key,
            title: stage.displayName,
            status: status,
            durationSeconds: durationSeconds(for: stage, events: events),
            startedAt: status == .running ? startedAt : nil,
            runningElapsedSeconds: status == .running ? runningElapsedSeconds : nil,
            isSynthetic: false
        )
    }
}

func formatStageDuration(_ seconds: Double) -> String {
    if seconds.isNaN || seconds.isInfinite || seconds < 0 {
        return "-"
    }
    if seconds < 60 {
        return "\(Int(seconds.rounded()))s"
    }
    let total = Int(seconds.rounded())
    let minutes = total / 60
    let secs = total % 60
    return "\(minutes)m \(secs)s"
}
