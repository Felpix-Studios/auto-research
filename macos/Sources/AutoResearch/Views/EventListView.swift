import AppKit
import SwiftUI

struct EventListView: View {
    let events: [EngineEvent]
    let workspaceURL: URL
    let currentStage: String?
    let verboseEvents: Bool

    var body: some View {
        ScrollView {
            LazyVStack(alignment: .leading, spacing: 0) {
                if events.isEmpty {
                    Text("No events yet")
                        .font(.callout)
                        .foregroundStyle(.secondary)
                        .padding(8)
                } else {
                    ForEach(events) { event in
                        row(event)
                    }
                }
            }
            .padding(8)
        }
    }

    @ViewBuilder
    private func row(_ event: EngineEvent) -> some View {
        if verboseEvents {
            verboseRow(event)
        } else {
            compactRow(event)
        }
    }

    private func compactRow(_ event: EngineEvent) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            rowLabel(event)
            if event.fatal == true {
                allLinks(for: event)
                    .padding(.leading, 78)
            } else {
                artifactLinkRow(for: event)
                    .padding(.leading, 78)
            }
        }
        .padding(.vertical, 5)
        .padding(.horizontal, 6)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(rowBackground(event))
        .clipShape(RoundedRectangle(cornerRadius: 5))
    }

    private func verboseRow(_ event: EngineEvent) -> some View {
        DisclosureGroup {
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
            .padding(.leading, 78)
            .padding(.bottom, 6)
        } label: {
            rowLabel(event)
        }
        .padding(.vertical, 5)
        .padding(.horizontal, 6)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(rowBackground(event))
        .clipShape(RoundedRectangle(cornerRadius: 5))
    }

    private func rowLabel(_ event: EngineEvent) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 10) {
            timeView(event)
            Circle()
                .fill(eventColor(event))
                .frame(width: 7, height: 7)
                .padding(.top, 3)
            Text(event.oneLineSummary)
                .font(.system(.callout, design: .monospaced))
                .foregroundStyle(eventColor(event))
                .fixedSize(horizontal: false, vertical: true)
            Spacer(minLength: 0)
        }
    }

    private func timeView(_ event: EngineEvent) -> some View {
        Text(shortTime(event.ts))
            .font(.caption2)
            .foregroundStyle(.secondary)
            .monospaced()
            .frame(width: 58, alignment: .leading)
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
        case .normal:
            return .primary
        }
    }

    private func rowBackground(_ event: EngineEvent) -> Color {
        if event.type == "stage_start", event.stage == currentStage {
            return Color.blue.opacity(0.12)
        }
        if case .error(let fatal) = EventDisplayKind.classify(event), fatal {
            return Color.red.opacity(0.08)
        }
        return Color.clear
    }

    private func shortTime(_ ts: String) -> String {
        guard let tRange = ts.range(of: "T") else {
            return ts
        }
        let afterT = ts[tRange.upperBound...]
        if let dotRange = afterT.range(of: ".") {
            return String(afterT[..<dotRange.lowerBound])
        }
        if let zRange = afterT.range(of: "Z") {
            return String(afterT[..<zRange.lowerBound])
        }
        return String(ts.suffix(8))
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
