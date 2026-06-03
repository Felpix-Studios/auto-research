import Foundation

struct EventListSnapshot: Equatable {
    let events: [EngineEvent]
    let activityGroups: [EventActivityGroup]
    let detailedEvents: [EngineEvent]
    let rawEvents: [EngineEvent]
    let logLinks: [EventPath]

    static let empty = EventListSnapshot(
        events: [],
        activityGroups: [],
        detailedEvents: [],
        rawEvents: [],
        logLinks: []
    )

    static func build(
        events: [EngineEvent],
        liveArtifacts: LiveArtifactDisk?,
        currentStage: String?,
        workspaceURL: URL
    ) -> EventListSnapshot {
        let detailed = events.filter(\.isDetailedVisible)
        let raw = events.filter { !$0.isMidCallNoise }
        return EventListSnapshot(
            events: events,
            activityGroups: EventActivityGroup.build(
                events: events,
                currentStage: currentStage,
                liveArtifacts: liveArtifacts
            ),
            detailedEvents: detailed,
            rawEvents: raw,
            logLinks: Self.logLinks(workspaceURL: workspaceURL)
        )
    }

    func filteredEvents(for detailLevel: EventDetailLevel) -> [EngineEvent] {
        switch detailLevel {
        case .compact:
            return events.filter(\.isCompactVisible)
        case .detailed:
            return detailedEvents
        case .raw:
            return rawEvents
        }
    }

    func countText(for detailLevel: EventDetailLevel) -> String {
        switch detailLevel {
        case .compact:
            return "\(activityGroups.count) groups · \(events.count) loaded"
        case .detailed:
            return "\(detailedEvents.count) shown · \(events.count) loaded"
        case .raw:
            return "\(rawEvents.count) shown · \(events.count) loaded"
        }
    }

    private static func logLinks(workspaceURL: URL) -> [EventPath] {
        [
            EventPath(label: "Stdout", path: "control/engine.stdout.log", systemImage: "terminal"),
            EventPath(label: "Stderr", path: "control/engine.stderr.log", systemImage: "exclamationmark.triangle"),
        ].filter { link in
            FileManager.default.fileExists(
                atPath: workspaceURL.appendingPathComponent(link.path).path
            )
        }
    }
}

struct EventPath: Identifiable, Hashable {
    var id: String { path }
    let label: String
    let path: String
    let systemImage: String
}
