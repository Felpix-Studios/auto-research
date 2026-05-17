import SwiftUI

struct CredentialPromptView: View {
    @Environment(\.dismiss) private var dismiss
    @EnvironmentObject var settings: AppSettings
    let request: CredentialRequest
    @ObservedObject var thread: ResearchThread

    @State private var secret: String = ""
    @State private var errorMessage: String? = nil

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            HStack {
                Label(request.displayName, systemImage: "key.fill")
                    .font(.title3)
                    .bold()
                Spacer()
            }

            Text(request.purpose)
                .foregroundStyle(.secondary)

            SecureField(request.displayName, text: $secret)
                .textFieldStyle(.roundedBorder)

            if let url = URL(string: request.docsURL) {
                Link("Open provider documentation", destination: url)
                    .font(.caption)
            }

            Text("The key is stored in macOS Keychain and passed to resumed engine runs as \(request.envVar). It is not written to workspace files.")
                .font(.caption)
                .foregroundStyle(.secondary)

            if let errorMessage {
                Text(errorMessage)
                    .foregroundStyle(.red)
                    .font(.caption)
                    .textSelection(.enabled)
            }

            HStack {
                Spacer()
                Button("Cancel") {
                    dismiss()
                }
                Button("Save and Resume") {
                    saveAndResume()
                }
                .buttonStyle(.borderedProminent)
                .disabled(secret.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
        }
        .padding(22)
        .frame(width: 460)
    }

    private func saveAndResume() {
        do {
            try CredentialStore.shared.set(secret.trimmingCharacters(in: .whitespacesAndNewlines), for: request.provider)
            thread.credentialRequest = nil
            dismiss()
            thread.resume(settings: settings)
        } catch {
            errorMessage = error.localizedDescription
        }
    }
}
