import SwiftUI
import AppKit
import UniformTypeIdentifiers

struct FileDropZone: View {
    @Binding var urls: [URL]
    var title: String = "Drop PDF papers here"

    @State private var isTargeted: Bool = false

    var body: some View {
        VStack(spacing: 8) {
            Image(systemName: "doc.richtext")
                .font(.largeTitle)
                .foregroundStyle(.secondary)
            Text(title).font(.headline)
            Text("\(urls.count) file(s) selected")
                .foregroundStyle(.secondary)
                .font(.caption)
            Button("Choose Files...") { openPanel() }
        }
        .frame(maxWidth: .infinity, minHeight: 120)
        .padding(20)
        .background(
            RoundedRectangle(cornerRadius: 10)
                .fill(isTargeted ? Color.accentColor.opacity(0.1) : Color.secondary.opacity(0.05))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 10)
                .stroke(
                    isTargeted ? Color.accentColor : Color.secondary.opacity(0.3),
                    style: StrokeStyle(lineWidth: isTargeted ? 2 : 1, dash: [6, 4])
                )
        )
        .onDrop(of: [UTType.fileURL], isTargeted: $isTargeted) { providers in
            handleDrop(providers)
        }
    }

    private func handleDrop(_ providers: [NSItemProvider]) -> Bool {
        var willLoad = false
        for provider in providers {
            guard provider.hasItemConformingToTypeIdentifier(UTType.fileURL.identifier) else {
                continue
            }
            willLoad = true
            provider.loadItem(forTypeIdentifier: UTType.fileURL.identifier, options: nil) { item, _ in
                let resolved: URL?
                if let data = item as? Data {
                    resolved = URL(dataRepresentation: data, relativeTo: nil)
                } else if let url = item as? URL {
                    resolved = url
                } else if let nsurl = item as? NSURL {
                    resolved = nsurl as URL
                } else {
                    resolved = nil
                }
                guard let url = resolved else { return }
                Task { @MainActor in
                    if url.pathExtension.lowercased() == "pdf" && !urls.contains(url) {
                        urls.append(url)
                    }
                }
            }
        }
        return willLoad
    }

    @MainActor
    private func openPanel() {
        let panel = NSOpenPanel()
        panel.allowsMultipleSelection = true
        panel.canChooseFiles = true
        panel.canChooseDirectories = false
        panel.allowedContentTypes = [.pdf]
        if panel.runModal() == .OK {
            for url in panel.urls where !urls.contains(url) {
                urls.append(url)
            }
        }
    }
}
