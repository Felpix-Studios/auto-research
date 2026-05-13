import SwiftUI

struct NewThreadSheet: View {
    @EnvironmentObject var store: ThreadStore
    @EnvironmentObject var settings: AppSettings
    @Binding var isPresented: Bool
    var onCreated: ((ResearchThread) -> Void)? = nil

    @State private var name: String = ""
    @State private var field: ResearchField = .econ
    @State private var budget: BudgetMode = .caffeinatedPostDoc
    @State private var pdfURLs: [URL] = []
    @State private var errorMessage: String? = nil
    @State private var isCreating: Bool = false
    @State private var startAfterCreate: Bool = true

    init(isPresented: Binding<Bool>, onCreated: @escaping (ResearchThread) -> Void = { _ in }) {
        self._isPresented = isPresented
        self.onCreated = onCreated
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("New Research Thread").font(.title3).bold()

            VStack(alignment: .leading, spacing: 4) {
                Text("Name").bold()
                TextField("Project name", text: $name)
                    .textFieldStyle(.roundedBorder)
            }

            VStack(alignment: .leading, spacing: 4) {
                Text("Field of study").bold()
                Picker("Field of study", selection: $field) {
                    ForEach(ResearchField.allCases) { f in
                        Text(f.displayName).tag(f)
                    }
                }
                .labelsHidden()
                .pickerStyle(.segmented)
            }

            VStack(alignment: .leading, spacing: 4) {
                Text("Budget mode").bold()
                BudgetPicker(selection: $budget)
            }

            FileDropZone(urls: $pdfURLs, title: "Drop PDF papers (3-10 recommended)")

            Toggle("Start immediately after creating", isOn: $startAfterCreate)

            if let err = errorMessage {
                Text(err)
                    .foregroundStyle(.red)
                    .font(.callout)
                    .fixedSize(horizontal: false, vertical: true)
            }

            HStack {
                Spacer()
                Button("Cancel") { isPresented = false }
                    .keyboardShortcut(.cancelAction)
                Button(isCreating ? "Creating..." : "Create") { create() }
                    .buttonStyle(.borderedProminent)
                    .keyboardShortcut(.defaultAction)
                    .disabled(
                        name.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                        || pdfURLs.isEmpty
                        || isCreating
                    )
            }
        }
        .frame(minWidth: 640, minHeight: 540)
        .padding(20)
        .onAppear {
            field = settings.defaultField
            budget = settings.defaultBudgetMode
        }
    }

    private func create() {
        isCreating = true
        errorMessage = nil
        Task {
            do {
                let thread = try store.createThread(
                    name: name,
                    field: field,
                    budget: budget,
                    pdfURLs: pdfURLs
                )
                if startAfterCreate {
                    thread.start(settings: settings)
                }
                onCreated?(thread)
                isPresented = false
            } catch {
                errorMessage = error.localizedDescription
            }
            isCreating = false
        }
    }
}
