import SwiftUI

struct NewThreadSheet: View {
    @EnvironmentObject var store: ThreadStore
    @EnvironmentObject var settings: AppSettings
    @Binding var isPresented: Bool
    var onCreated: ((ResearchThread) -> Void)? = nil

    @State private var name: String = ""
    @State private var field: ResearchField = .econ
    @State private var otherFieldText: String = ""
    @State private var budget: BudgetMode = .caffeinatedPostDoc
    @State private var researchIdea: String = ""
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
                FieldPicker(selection: $field, otherFieldText: $otherFieldText)
            }

            VStack(alignment: .leading, spacing: 4) {
                Text("Effort").bold()
                BudgetPicker(selection: $budget, costEstimates: settings.budgetCostEstimates)
            }

            VStack(alignment: .leading, spacing: 8) {
                Text("Kickstart").bold()
                VStack(alignment: .leading, spacing: 4) {
                    Text("Research Idea")
                        .font(.callout.weight(.medium))
                    TextField(
                        "Did 2014–2019 minimum wage increases reduce restaurant employment in adjacent counties?",
                        text: $researchIdea,
                        axis: .vertical
                    )
                    .textFieldStyle(.roundedBorder)
                    .lineLimit(3...6)
                }

                FileDropZone(urls: $pdfURLs, title: "Drop PDF papers")
            }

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
                    .disabled(!canCreate)
            }
        }
        .frame(minWidth: 680, minHeight: 680)
        .padding(20)
        .onAppear {
            field = settings.defaultField
            budget = settings.defaultBudgetMode
        }
    }

    private func create() {
        let trimmedName = name.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmedName.isEmpty else {
            errorMessage = "Enter a project name."
            return
        }
        guard fieldIsValid else {
            errorMessage = "Enter a field of study for Other."
            return
        }
        guard hasKickstart else {
            errorMessage = "Add a research idea, upload PDF papers, or both."
            return
        }
        isCreating = true
        errorMessage = nil
        Task {
            do {
                let thread = try store.createThread(
                    name: trimmedName,
                    field: field,
                    fieldLabel: field == .other ? trimmedOtherField : nil,
                    budget: budget,
                    researchIdea: trimmedResearchIdea,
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

    private var trimmedResearchIdea: String {
        researchIdea.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    private var trimmedOtherField: String {
        otherFieldText.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    private var fieldIsValid: Bool {
        field != .other || !trimmedOtherField.isEmpty
    }

    private var hasKickstart: Bool {
        !trimmedResearchIdea.isEmpty || !pdfURLs.isEmpty
    }

    private var canCreate: Bool {
        !name.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            && fieldIsValid
            && hasKickstart
            && !isCreating
    }
}
