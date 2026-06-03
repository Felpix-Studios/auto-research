import AppKit
import SwiftUI
import UniformTypeIdentifiers

struct ProjectInputBar: View {
    @EnvironmentObject var settings: AppSettings
    @ObservedObject var thread: ResearchThread

    @State private var message: String = ""
    @State private var attachments: [URL] = []
    @State private var isSending: Bool = false
    @State private var errorMessage: String? = nil

    private var canSend: Bool {
        !isSending && (
            !message.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            || !attachments.isEmpty
        )
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            if !attachments.isEmpty {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 6) {
                        ForEach(attachments, id: \.self) { url in
                            HStack(spacing: 4) {
                                Label(url.lastPathComponent, systemImage: "doc")
                                    .lineLimit(1)
                                Button {
                                    attachments.removeAll { $0 == url }
                                } label: {
                                    Image(systemName: "xmark.circle.fill")
                                }
                                .buttonStyle(.plain)
                                .foregroundStyle(.secondary)
                            }
                            .font(.caption)
                            .padding(.horizontal, 8)
                            .padding(.vertical, 4)
                            .background(Color.secondary.opacity(0.10))
                            .clipShape(RoundedRectangle(cornerRadius: 6))
                        }
                    }
                }
            }

            HStack(alignment: .bottom, spacing: 8) {
                Button {
                    chooseAttachments()
                } label: {
                    Image(systemName: "paperclip")
                        .frame(width: 24, height: 24)
                }
                .help("Attach PDF")

                TextField("Add steering note for the next stage", text: $message, axis: .vertical)
                    .textFieldStyle(.roundedBorder)
                    .lineLimit(1...4)
                    .frame(minWidth: 0, maxWidth: .infinity)

                Button {
                    send()
                } label: {
                    Image(systemName: "paperplane.fill")
                        .frame(width: 24, height: 24)
                }
                .buttonStyle(.borderedProminent)
                .disabled(!canSend)
                .help("Send")
            }

            if let errorMessage {
                Text(errorMessage)
                    .foregroundStyle(.red)
                    .font(.caption)
                    .textSelection(.enabled)
            }
        }
    }

    private func chooseAttachments() {
        let panel = NSOpenPanel()
        panel.allowsMultipleSelection = true
        panel.canChooseFiles = true
        panel.canChooseDirectories = false
        panel.allowedContentTypes = [.pdf]
        if panel.runModal() == .OK {
            for url in panel.urls where !attachments.contains(url) {
                attachments.append(url)
            }
        }
    }

    private func send() {
        isSending = true
        errorMessage = nil
        let draft = message
        let selected = attachments
        Task {
            do {
                try await thread.queueInput(message: draft, attachments: selected, settings: settings)
                message = ""
                attachments = []
            } catch {
                errorMessage = error.localizedDescription
            }
            isSending = false
        }
    }
}
