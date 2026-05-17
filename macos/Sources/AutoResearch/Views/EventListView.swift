import AppKit
import SwiftUI

/// User-selectable density for the event stream. Persisted in @AppStorage as a String.
enum EventDetailLevel: String, CaseIterable, Identifiable {
    case compact
    case detailed
    case raw

    var id: String { rawValue }

    var label: String {
        switch self {
        case .compact: return "Activity"
        case .detailed: return "Details"
        case .raw: return "Raw"
        }
    }

    /// Cycle order for the keyboard shortcut: compact → detailed → raw → compact …
    func next() -> EventDetailLevel {
        switch self {
        case .compact: return .detailed
        case .detailed: return .raw
        case .raw: return .compact
        }
    }
}

struct EventListSnapshot: Equatable {
    let events: [EngineEvent]
    let activityGroups: [EventActivityGroup]
    let detailedEvents: [EngineEvent]
    let rawEvents: [EngineEvent]
    let logLinks: [EventPath]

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

struct EventListView: View {
    let snapshot: EventListSnapshot
    let workspaceURL: URL
    let currentStage: String?
    @Binding var detailLevel: EventDetailLevel

    @State private var expandedRawIDs: Set<UUID> = []
    @State private var expandedActivityIDs: Set<String> = []
    @State private var hudText: String? = nil
    @State private var hudHideTask: DispatchWorkItem? = nil

    init(
        events: [EngineEvent],
        liveArtifacts: LiveArtifactDisk?,
        workspaceURL: URL,
        currentStage: String?,
        detailLevel: Binding<EventDetailLevel>
    ) {
        self.snapshot = EventListSnapshot.build(
            events: events,
            liveArtifacts: liveArtifacts,
            currentStage: currentStage,
            workspaceURL: workspaceURL
        )
        self.workspaceURL = workspaceURL
        self.currentStage = currentStage
        self._detailLevel = detailLevel
    }

    var body: some View {
        let _ = ViewRenderProbe.mark("EventListView")
        ZStack(alignment: .topTrailing) {
            VStack(alignment: .leading, spacing: 0) {
                topChrome
                Divider().opacity(0.5)
                scrollContent
            }

            if let hud = hudText {
                hudPill(hud)
                    .padding(10)
                    .transition(.opacity.combined(with: .move(edge: .top)))
            }
        }
        .onChange(of: detailLevel) { _, newValue in
            showHUD("\(newValue.label) events")
        }
    }

    // MARK: - Top chrome

    private var topChrome: some View {
        HStack(spacing: 12) {
            Picker("Detail", selection: $detailLevel) {
                ForEach(EventDetailLevel.allCases) { level in
                    Text(level.label).tag(level)
                }
            }
            .pickerStyle(.segmented)
            .labelsHidden()
            .frame(maxWidth: 280, alignment: .leading)

            if !snapshot.logLinks.isEmpty {
                LinkFlow(spacing: 6) {
                    ForEach(snapshot.logLinks) { link in
                        EventPathLink(link: link, workspaceURL: workspaceURL)
                    }
                }
                .frame(maxWidth: 180, alignment: .leading)
            }

            Spacer()

            if !snapshot.events.isEmpty {
                Text(snapshot.countText(for: detailLevel))
                    .font(.caption2)
                    .foregroundStyle(.secondary)
            }
        }
        .padding(.horizontal, 8)
        .padding(.vertical, 6)
    }

    // MARK: - Scroll content

    private var scrollContent: some View {
        ScrollView {
            LazyVStack(alignment: .leading, spacing: 2) {
                if snapshot.events.isEmpty {
                    Text("No events yet")
                        .font(.callout)
                        .foregroundStyle(.secondary)
                        .padding(8)
                } else {
                    rows
                }
            }
            .padding(8)
        }
    }

    @ViewBuilder
    private var rows: some View {
        switch detailLevel {
        case .compact:
            ForEach(snapshot.activityGroups) { group in
                activityRow(group)
            }
        case .detailed, .raw:
            ForEach(snapshot.filteredEvents(for: detailLevel)) { event in
                row(event)
            }
        }
    }

    @ViewBuilder
    private func row(_ event: EngineEvent) -> some View {
        switch detailLevel {
        case .compact:
            EmptyView()
        case .detailed:
            detailedRow(event)
        case .raw:
            rawRow(event)
        }
    }

    // MARK: - Compact

    private func activityRow(_ group: EventActivityGroup) -> some View {
        ActivityGroupRow(
            group: group,
            isExpanded: expandedActivityIDs.contains(group.id),
            artifactLinks: links(for: group, includeTraces: false),
            traceLinks: links(for: group, includeTraces: true),
            workspaceURL: workspaceURL,
            toggle: {
                withAnimation(.easeInOut(duration: 0.15)) {
                    if expandedActivityIDs.contains(group.id) {
                        expandedActivityIDs.remove(group.id)
                    } else {
                        expandedActivityIDs.insert(group.id)
                    }
                }
            }
        )
    }

    // MARK: - Detailed

    private func detailedRow(_ event: EngineEvent) -> some View {
        HStack(alignment: .top, spacing: 0) {
            Rectangle()
                .fill(eventColor(event))
                .frame(width: 2)
                .opacity(0.85)

            VStack(alignment: .leading, spacing: 6) {
                rowLabel(event)
                allLinks(for: event)
                    .padding(.leading, EventRowMetrics.summaryLeadingInset)
            }
            .padding(.leading, 8)
            .padding(.vertical, 5)
            .padding(.trailing, 6)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .background(rowBackground(event))
        .overlay(rowOverlay(event))
        .clipShape(RoundedRectangle(cornerRadius: 8))
    }

    // MARK: - Raw (collapsible)

    private func rawRow(_ event: EngineEvent) -> some View {
        let isExpanded = expandedRawIDs.contains(event.id)
        return VStack(alignment: .leading, spacing: 6) {
            rowLabel(event, chevronSystemName: isExpanded ? "chevron.down" : "chevron.right")
            .contentShape(Rectangle())
            .onTapGesture {
                withAnimation(.easeInOut(duration: 0.15)) {
                    if isExpanded {
                        expandedRawIDs.remove(event.id)
                    } else {
                        expandedRawIDs.insert(event.id)
                    }
                }
            }

            if isExpanded {
                VStack(alignment: .leading, spacing: 8) {
                    allLinks(for: event)
                    Text(event.rawPrettyJSON)
                        .font(.system(.caption, design: .monospaced))
                        .textSelection(.enabled)
                        .padding(8)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .background(Color.secondary.opacity(0.08))
                        .clipShape(RoundedRectangle(cornerRadius: 6))
                }
                .padding(.leading, EventRowMetrics.summaryLeadingInset)
                .transition(.opacity.combined(with: .move(edge: .top)))
            }
        }
        .padding(.vertical, 5)
        .padding(.horizontal, 6)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(rowBackground(event))
        .overlay(rowOverlay(event))
        .clipShape(RoundedRectangle(cornerRadius: 8))
    }

    // MARK: - Shared row pieces

    private func rowLabel(_ event: EngineEvent, chevronSystemName: String? = nil) -> some View {
        EventRowLabel(
            event: event,
            color: eventColor(event),
            chevronSystemName: chevronSystemName
        )
    }

    @ViewBuilder
    private func allLinks(for event: EngineEvent) -> some View {
        let links = dedupe(artifactLinks(for: event) + traceLinks(for: event))
        if !links.isEmpty {
            LinkFlow(spacing: 8) {
                ForEach(links) { link in
                    EventPathLink(link: link, workspaceURL: workspaceURL)
                }
            }
        }
    }

    @ViewBuilder
    private func artifactLinkRow(for event: EngineEvent) -> some View {
        let links = artifactLinks(for: event)
        if !links.isEmpty {
            LinkFlow(spacing: 8) {
                ForEach(links) { link in
                    EventPathLink(link: link, workspaceURL: workspaceURL)
                }
            }
        }
    }

    private func artifactLinks(for event: EngineEvent) -> [EventPath] {
        var out: [EventPath] = []
        if let path = event.artifactPath, !path.isEmpty {
            out.append(EventPath(label: path, path: event.absolutePath ?? path, systemImage: "doc"))
        }
        for path in event.recentArtifactPaths where !path.isEmpty {
            out.append(EventPath(label: path, path: path, systemImage: "doc"))
        }
        if let path = event.sidecarPath, !path.isEmpty {
            out.append(EventPath(label: path, path: path, systemImage: "doc.badge.gearshape"))
        }
        if let path = event.artifactSummaryPath, !path.isEmpty {
            out.append(EventPath(label: path, path: path, systemImage: "doc.badge.gearshape"))
        }
        for path in event.outputFiles where !path.isEmpty {
            out.append(EventPath(label: path, path: path, systemImage: "doc"))
        }
        return dedupe(out)
    }

    private func links(for group: EventActivityGroup, includeTraces: Bool) -> [EventPath] {
        if includeTraces {
            return dedupe(group.events.flatMap { traceLinks(for: $0) })
        }
        return dedupe(group.artifactPaths.map { EventPath(label: $0, path: $0, systemImage: "doc") })
    }

    private func traceLinks(for event: EngineEvent) -> [EventPath] {
        let raw = [
            ("Prompt", event.promptPath, "text.alignleft"),
            ("Trace", event.tracePath, "folder"),
            ("Stream", event.streamPath, "waveform.path.ecg"),
            ("Assistant", event.assistantTextPath, "text.bubble"),
            ("Result", event.resultTextPath, "doc.text"),
        ]
        return raw.compactMap { label, path, image in
            guard let path, !path.isEmpty else { return nil }
            return EventPath(label: label, path: path, systemImage: image)
        }
    }

    private func dedupe(_ links: [EventPath]) -> [EventPath] {
        var seen: Set<String> = []
        return links.filter { link in
            if seen.contains(link.path) { return false }
            seen.insert(link.path)
            return true
        }
    }

    private func eventColor(_ event: EngineEvent) -> Color {
        switch EventDisplayKind.classify(event) {
        case .stage:
            return .blue
        case .error(let fatal):
            return fatal ? .red : .orange
        case .control:
            return .orange
        case .artifact:
            return .green
        case .userInput:
            return .blue
        case .midCall:
            return .secondary
        case .normal:
            return .primary
        }
    }

    private func rowBackground(_ event: EngineEvent) -> Color {
        if case .error(let fatal) = EventDisplayKind.classify(event), fatal {
            return Color.red.opacity(0.08)
        }
        return Color.clear
    }

    @ViewBuilder
    private func rowOverlay(_ event: EngineEvent) -> some View {
        if event.type == "stage_start", event.stage == currentStage {
            RoundedRectangle(cornerRadius: 8)
                .stroke(Color.accentColor.opacity(0.5), lineWidth: 1)
        }
    }

    // MARK: - HUD

    private func showHUD(_ text: String) {
        hudHideTask?.cancel()
        withAnimation(.easeOut(duration: 0.2)) {
            hudText = text
        }
        let task = DispatchWorkItem {
            withAnimation(.easeIn(duration: 0.25)) {
                hudText = nil
            }
        }
        hudHideTask = task
        DispatchQueue.main.asyncAfter(deadline: .now() + 1.2, execute: task)
    }

    private func hudPill(_ text: String) -> some View {
        Text(text)
            .font(.caption.weight(.medium))
            .foregroundStyle(.white)
            .padding(.horizontal, 12)
            .padding(.vertical, 6)
            .background(Capsule().fill(Color.black.opacity(0.65)))
            .shadow(color: Color.black.opacity(0.18), radius: 6, x: 0, y: 2)
    }
}

private struct ActivityGroupRow: View {
    let group: EventActivityGroup
    let isExpanded: Bool
    let artifactLinks: [EventPath]
    let traceLinks: [EventPath]
    let workspaceURL: URL
    let toggle: () -> Void

    var body: some View {
        let _ = ViewRenderProbe.mark("ActivityGroupRow")
        VStack(alignment: .leading, spacing: 7) {
            Button(action: toggle) {
                HStack(alignment: .top, spacing: 10) {
                    Image(systemName: systemImage)
                        .font(.callout.weight(.semibold))
                        .foregroundStyle(color)
                        .frame(width: 18, height: 20)

                    VStack(alignment: .leading, spacing: 3) {
                        HStack(alignment: .firstTextBaseline, spacing: 8) {
                            Text(group.title)
                                .font(.callout.weight(.semibold))
                                .foregroundStyle(.primary)
                                .lineLimit(1)

                            Text(group.statusText)
                                .font(.caption2.weight(.medium))
                                .foregroundStyle(color)
                                .lineLimit(1)

                            Spacer(minLength: 0)

                            if group.events.count > 1 {
                                Image(systemName: isExpanded ? "chevron.down" : "chevron.right")
                                    .font(.caption2.weight(.semibold))
                                    .foregroundStyle(.secondary)
                            }
                        }

                        if !subtitle.isEmpty {
                            Text(subtitle)
                                .font(.caption)
                                .foregroundStyle(.secondary)
                                .lineLimit(2)
                        }
                    }
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)

            if !artifactLinks.isEmpty {
                LinkFlow(spacing: 8) {
                    ForEach(artifactLinks) { link in
                        EventPathLink(link: link, workspaceURL: workspaceURL)
                    }
                }
                .padding(.leading, 28)
            }

            if isExpanded, group.events.count > 1 {
                VStack(alignment: .leading, spacing: 3) {
                    ForEach(expandedEvents) { event in
                        HStack(alignment: .firstTextBaseline, spacing: 8) {
                            Text(event.localTimeString())
                                .font(.caption2)
                                .foregroundStyle(.tertiary)
                                .monospaced()
                                .frame(width: 64, alignment: .trailing)
                            Text(event.oneLineSummary)
                                .font(.caption)
                                .foregroundStyle(.secondary)
                                .lineLimit(2)
                                .frame(maxWidth: .infinity, alignment: .leading)
                        }
                    }
                }
                .padding(.leading, 28)
                .transition(.opacity.combined(with: .move(edge: .top)))
            }

            if isExpanded, !traceLinks.isEmpty {
                LinkFlow(spacing: 8) {
                    ForEach(traceLinks) { link in
                        EventPathLink(link: link, workspaceURL: workspaceURL)
                    }
                }
                .padding(.leading, 28)
                .transition(.opacity.combined(with: .move(edge: .top)))
            }
        }
        .padding(.vertical, 7)
        .padding(.horizontal, 8)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(background)
        .overlay(
            RoundedRectangle(cornerRadius: 8)
                .stroke(borderColor, lineWidth: 1)
        )
        .clipShape(RoundedRectangle(cornerRadius: 8))
    }

    private var subtitle: String {
        let facts = group.facts
        if facts.isEmpty {
            return group.latestEvent?.oneLineSummary ?? ""
        }
        return facts.joined(separator: " · ")
    }

    private var expandedEvents: [EngineEvent] {
        let materialTypes: Set<String> = [
            "artifact_activity",
            "artifact_summary",
            "stage_retrying",
            "stage_recovered",
            "artifact_salvaged",
            "checkpoint_reused",
            "plugin_prompt_warning",
            "claude_retry",
            "stage_start",
            "stage_end",
            "error",
        ]
        let material = group.events.filter { materialTypes.contains($0.type) }
        let combined = material + Array(group.events.suffix(12))
        var seen: Set<UUID> = []
        let deduped = combined.filter { event in
            if seen.contains(event.id) { return false }
            seen.insert(event.id)
            return true
        }
        return Array(deduped.suffix(12))
    }

    private var systemImage: String {
        switch group.kind {
        case .run:
            return "play.circle"
        case .stage:
            if group.statusText == "Done" { return "checkmark.circle.fill" }
            if group.statusText == "Retrying" { return "arrow.triangle.2.circlepath.circle" }
            if group.statusText == "Writing files" { return "doc.badge.plus" }
            if group.statusText == "Recovered" { return "wrench.and.screwdriver" }
            return "circle.dotted"
        case .userInput:
            return "person.crop.circle.badge.plus"
        case .error(let fatal):
            return fatal ? "xmark.octagon.fill" : "exclamationmark.triangle.fill"
        case .artifact:
            return "doc.on.doc"
        case .other:
            return "smallcircle.filled.circle"
        }
    }

    private var color: Color {
        switch group.kind {
        case .error(let fatal):
            return fatal ? .red : .orange
        case .stage:
            if group.statusText == "Done" { return .green }
            if group.statusText == "Retrying" { return .orange }
            if group.statusText == "Recovered" { return .green }
            return .accentColor
        case .artifact:
            return .green
        case .userInput:
            return .blue
        case .run:
            return .orange
        case .other:
            return .secondary
        }
    }

    private var background: Color {
        if case .error(let fatal) = group.kind, fatal {
            return Color.red.opacity(0.08)
        }
        return Color.clear
    }

    private var borderColor: Color {
        if case .error(let fatal) = group.kind, fatal {
            return Color.red.opacity(0.20)
        }
        return Color.secondary.opacity(0.08)
    }
}

private enum EventRowMetrics {
    static let chevronWidth: CGFloat = 14
    static let timeWidth: CGFloat = 64
    static let markerWidth: CGFloat = 14
    static let columnSpacing: CGFloat = 8
    static let firstLineHeight: CGFloat = 17

    static var summaryLeadingInset: CGFloat {
        chevronWidth + columnSpacing + timeWidth + columnSpacing + markerWidth + columnSpacing
    }
}

private struct EventRowLabel: View {
    let event: EngineEvent
    let color: Color
    let chevronSystemName: String?

    var body: some View {
        HStack(alignment: .top, spacing: EventRowMetrics.columnSpacing) {
            chevronColumn
            timeColumn
            markerColumn
            summaryColumn
            Spacer(minLength: 0)
        }
    }

    @ViewBuilder
    private var chevronColumn: some View {
        if let chevronSystemName {
            Image(systemName: chevronSystemName)
                .font(.caption2.weight(.semibold))
                .foregroundStyle(.secondary)
                .frame(
                    width: EventRowMetrics.chevronWidth,
                    height: EventRowMetrics.firstLineHeight,
                    alignment: .center
                )
        } else {
            Color.clear
                .frame(
                    width: EventRowMetrics.chevronWidth,
                    height: EventRowMetrics.firstLineHeight
                )
        }
    }

    private var timeColumn: some View {
        Text(event.localTimeString())
            .font(.caption2)
            .foregroundStyle(.tertiary)
            .monospaced()
            .frame(
                width: EventRowMetrics.timeWidth,
                height: EventRowMetrics.firstLineHeight,
                alignment: .trailing
            )
    }

    private var markerColumn: some View {
        Circle()
            .fill(color)
            .frame(width: 8, height: 8)
            .frame(
                width: EventRowMetrics.markerWidth,
                height: EventRowMetrics.firstLineHeight,
                alignment: .center
            )
    }

    private var summaryColumn: some View {
        Text(event.oneLineSummary)
            .font(.system(.callout, design: .monospaced))
            .foregroundStyle(color)
            .fixedSize(horizontal: false, vertical: true)
            .frame(maxWidth: .infinity, alignment: .leading)
    }
}

struct EventPath: Identifiable, Hashable {
    var id: String { path }
    let label: String
    let path: String
    let systemImage: String
}

private struct EventPathLink: View {
    let link: EventPath
    let workspaceURL: URL
    @State private var hovering = false

    var body: some View {
        Label(displayLabel, systemImage: link.systemImage)
            .font(.caption)
            .foregroundStyle(.green)
            .lineLimit(1)
            .underline(hovering)
            .padding(.horizontal, 4)
            .padding(.vertical, 2)
            .background(hovering ? Color.green.opacity(0.10) : Color.clear)
            .clipShape(RoundedRectangle(cornerRadius: 4))
            .help("\(link.path)\nClick to open. Command-click to reveal in Finder.")
            .onHover { inside in
                hovering = inside
                if inside {
                    NSCursor.pointingHand.push()
                } else {
                    NSCursor.pop()
                }
            }
            .onTapGesture {
                openPath(link.path, revealInFinder: NSEvent.modifierFlags.contains(.command))
            }
    }

    private var displayLabel: String {
        switch link.label {
        case "Prompt", "Trace", "Stream", "Assistant", "Result", "Stdout", "Stderr":
            return link.label
        default:
            return EventActivityGroup.compactPathLabel(link.label)
        }
    }

    private func openPath(_ path: String, revealInFinder: Bool) {
        let url = path.hasPrefix("/")
            ? URL(fileURLWithPath: path)
            : workspaceURL.appendingPathComponent(path)
        if revealInFinder {
            NSWorkspace.shared.activateFileViewerSelecting([url])
        } else {
            NSWorkspace.shared.open(url)
        }
    }
}

private struct LinkFlow<Content: View>: View {
    let spacing: CGFloat
    let minimumWidth: CGFloat
    @ViewBuilder let content: Content

    init(spacing: CGFloat, minimumWidth: CGFloat = 96, @ViewBuilder content: () -> Content) {
        self.spacing = spacing
        self.minimumWidth = minimumWidth
        self.content = content()
    }

    var body: some View {
        LazyVGrid(
            columns: [
                GridItem(
                    .adaptive(minimum: minimumWidth, maximum: 260),
                    spacing: spacing,
                    alignment: .leading
                )
            ],
            alignment: .leading,
            spacing: spacing
        ) {
            content
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}
