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
        case .compact: return "Compact"
        case .detailed: return "Detailed"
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

struct EventListView: View {
    let events: [EngineEvent]
    let workspaceURL: URL
    let currentStage: String?
    @Binding var detailLevel: EventDetailLevel

    @State private var expandedRawIDs: Set<UUID> = []
    @State private var hudText: String? = nil
    @State private var hudHideTask: DispatchWorkItem? = nil

    var body: some View {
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

            Spacer()

            if !events.isEmpty {
                Text("\(filteredEvents.count) shown · \(events.count) loaded")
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
                if events.isEmpty {
                    Text("No events yet")
                        .font(.callout)
                        .foregroundStyle(.secondary)
                        .padding(8)
                } else {
                    ForEach(filteredEvents) { event in
                        row(event)
                    }
                }
            }
            .padding(8)
            .animation(.easeInOut(duration: 0.15), value: detailLevel)
        }
    }

    /// New logs keep only compact events in events.jsonl. Old logs may still contain
    /// thousands of mid-call rows, so all modes filter those out unless linked from a
    /// finished Claude call's trace artifacts.
    private var filteredEvents: [EngineEvent] {
        switch detailLevel {
        case .compact:
            return events.filter(\.isCompactVisible)
        case .detailed:
            return events.filter(\.isDetailedVisible)
        case .raw:
            return events.filter { !$0.isMidCallNoise }
        }
    }

    @ViewBuilder
    private func row(_ event: EngineEvent) -> some View {
        switch detailLevel {
        case .compact:
            compactRow(event)
        case .detailed:
            detailedRow(event)
        case .raw:
            rawRow(event)
        }
    }

    // MARK: - Compact

    private func compactRow(_ event: EngineEvent) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            rowLabel(event)
            if event.fatal == true {
                allLinks(for: event)
                    .padding(.leading, EventRowMetrics.summaryLeadingInset)
            } else {
                artifactLinkRow(for: event)
                    .padding(.leading, EventRowMetrics.summaryLeadingInset)
            }
        }
        .padding(.vertical, 5)
        .padding(.horizontal, 6)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(rowBackground(event))
        .overlay(rowOverlay(event))
        .clipShape(RoundedRectangle(cornerRadius: 8))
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
        let links = dedupe(artifactLinks(for: event) + traceLinks(for: event) + logLinks())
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
        for path in event.outputFiles where !path.isEmpty {
            out.append(EventPath(label: path, path: path, systemImage: "doc"))
        }
        return dedupe(out)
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

    private func logLinks() -> [EventPath] {
        [
            EventPath(label: "Stdout", path: "control/engine.stdout.log", systemImage: "terminal"),
            EventPath(label: "Stderr", path: "control/engine.stderr.log", systemImage: "exclamationmark.triangle"),
        ].filter { link in
            FileManager.default.fileExists(
                atPath: workspaceURL.appendingPathComponent(link.path).path
            )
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
        Label(link.label, systemImage: link.systemImage)
            .font(.caption)
            .foregroundStyle(.green)
            .lineLimit(1)
            .underline(hovering)
            .padding(.horizontal, 4)
            .padding(.vertical, 2)
            .background(hovering ? Color.green.opacity(0.10) : Color.clear)
            .clipShape(RoundedRectangle(cornerRadius: 4))
            .help("Click to open. Command-click to reveal in Finder.")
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
    @ViewBuilder let content: Content

    init(spacing: CGFloat, @ViewBuilder content: () -> Content) {
        self.spacing = spacing
        self.content = content()
    }

    var body: some View {
        HStack(spacing: spacing) {
            content
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}
