import AppKit
import SwiftUI

struct EventListView: View {
    let events: [EngineEvent]
    let workspaceURL: URL
    let detailed: Bool

    var body: some View {
        ScrollView {
            LazyVStack(alignment: .leading, spacing: 3) {
                ForEach(events) { event in
                    row(event)
                }
            }
            .padding(8)
        }
    }

    private func row(_ event: EngineEvent) -> some View {
        if detailed {
            AnyView(detailedRow(event))
        } else {
            AnyView(compactRow(event))
        }
    }

    private func compactRow(_ event: EngineEvent) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                timeView(event)
                Text(event.oneLineSummary)
                    .font(.system(.callout, design: .monospaced))
                    .foregroundStyle(eventColor(event))
                    .fixedSize(horizontal: false, vertical: true)
                Spacer(minLength: 0)
            }
            fileLinks(for: event)
                .padding(.leading, 68)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func detailedRow(_ event: EngineEvent) -> some View {
        DisclosureGroup {
            VStack(alignment: .leading, spacing: 8) {
                fileLinks(for: event)
                traceLinks(for: event)
                Text(event.rawPrettyJSON)
                    .font(.system(.caption, design: .monospaced))
                    .textSelection(.enabled)
                    .padding(8)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(Color.secondary.opacity(0.08))
                    .clipShape(RoundedRectangle(cornerRadius: 6))
            }
            .padding(.leading, 68)
            .padding(.bottom, 6)
        } label: {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                timeView(event)
                Text(event.oneLineSummary)
                    .font(.system(.callout, design: .monospaced))
                    .foregroundStyle(eventColor(event))
                    .fixedSize(horizontal: false, vertical: true)
                Spacer(minLength: 0)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func timeView(_ event: EngineEvent) -> some View {
        Group {
            Text(shortTime(event.ts))
                .font(.caption2)
                .foregroundStyle(.secondary)
                .monospaced()
                .frame(width: 60, alignment: .leading)
        }
    }

    private func fileLinks(for event: EngineEvent) -> some View {
        let links = artifactLinks(for: event)
        return FlowLayout(spacing: 8) {
            ForEach(links, id: \.path) { link in
                linkView(label: link.label, path: link.path, systemImage: "doc")
            }
        }
    }

    private func traceLinks(for event: EngineEvent) -> some View {
        let links = [
            ("Prompt", event.promptPath, "text.alignleft"),
            ("Trace", event.tracePath, "folder"),
            ("Assistant", event.assistantTextPath, "text.bubble"),
            ("Result", event.resultTextPath, "doc.text"),
        ].compactMap { label, path, image -> (String, String, String)? in
            guard let path, !path.isEmpty else { return nil }
            return (label, path, image)
        }
        return FlowLayout(spacing: 8) {
            ForEach(links, id: \.1) { label, path, image in
                linkView(label: label, path: path, systemImage: image)
            }
        }
    }

    private func linkView(label: String, path: String, systemImage: String) -> some View {
        Label(label, systemImage: systemImage)
            .font(.caption)
            .foregroundStyle(.green)
            .lineLimit(1)
            .help("Click to open. Command-click to reveal in Finder.")
            .onTapGesture {
                openPath(path, revealInFinder: NSEvent.modifierFlags.contains(.command))
            }
    }

    private func artifactLinks(for event: EngineEvent) -> [(label: String, path: String)] {
        var out: [(String, String)] = []
        if let path = event.artifactPath, !path.isEmpty {
            out.append((path, event.absolutePath ?? path))
        }
        for path in event.outputFiles where !path.isEmpty {
            out.append((path, path))
        }
        var seen: Set<String> = []
        return out.filter { item in
            if seen.contains(item.1) { return false }
            seen.insert(item.1)
            return true
        }
    }

    private func eventColor(_ event: EngineEvent) -> Color {
        if event.type == "error" && (event.fatal ?? false) {
            return .red
        }
        if event.type == "file_created" || event.type == "attachment_queued" || !event.outputFiles.isEmpty {
            return .green
        }
        if event.type == "file_modified" {
            return .green.opacity(0.8)
        }
        return .primary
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

private struct FlowLayout<Content: View>: View {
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
