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
    @State private var analysisLanguage: AnalysisLanguage = .r
    @State private var providerMode: ProviderMode = .claudeCodeCLI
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
        ScrollView {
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

                VStack(alignment: .leading, spacing: 6) {
                    Text("Analysis").bold()
                    Picker("Analysis language", selection: $analysisLanguage) {
                        ForEach(AnalysisLanguage.allCases) { language in
                            Text(language.displayName).tag(language)
                        }
                    }
                    .pickerStyle(.segmented)
                    Text(analysisLanguage.summary)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }

                VStack(alignment: .leading, spacing: 6) {
                    Text("Provider").bold()
                    providerPicker
                    if let reason = providerMode.availability(settings: settings).reason {
                        Text(reason)
                            .font(.caption)
                            .foregroundStyle(.red)
                    }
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
            .padding(20)
        }
        .frame(minWidth: 560, idealWidth: 720, minHeight: 520, idealHeight: 760)
        .onAppear {
            field = settings.defaultField
            budget = settings.defaultBudgetMode
            if ProviderMode.claudeCodeCLI.availability(settings: settings).enabled {
                providerMode = .claudeCodeCLI
            } else if let firstEnabled = ProviderMode.allCases.first(where: { $0.availability(settings: settings).enabled }) {
                providerMode = firstEnabled
            } else {
                providerMode = .claudeCodeCLI
            }
        }
    }

    private var providerPicker: some View {
        LazyVGrid(columns: [GridItem(.adaptive(minimum: 145), spacing: 8)], alignment: .leading, spacing: 8) {
            ForEach(ProviderMode.allCases) { mode in
                let availability = mode.availability(settings: settings)
                Button {
                    if availability.enabled {
                        providerMode = mode
                    }
                } label: {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(mode.displayName)
                            .font(.callout.weight(.medium))
                        if let reason = availability.reason {
                            Text(reason)
                                .font(.caption2)
                                .foregroundStyle(.secondary)
                                .lineLimit(2)
                        }
                    }
                    .padding(.horizontal, 10)
                    .padding(.vertical, 7)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .frame(minHeight: 54)
                }
                .buttonStyle(.plain)
                .opacity(availability.enabled ? 1 : 0.45)
                .disabled(!availability.enabled)
                .background(
                    RoundedRectangle(cornerRadius: 7)
                        .fill(providerMode == mode ? Color.accentColor.opacity(0.12) : Color.clear)
                )
                .overlay(
                    RoundedRectangle(cornerRadius: 7)
                        .stroke(
                            providerMode == mode ? Color.accentColor : Color.secondary.opacity(0.35),
                            lineWidth: providerMode == mode ? 1.5 : 1
                        )
                )
            }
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
                    providerMode: providerMode,
                    analysisLanguage: analysisLanguage,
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
            && providerMode.availability(settings: settings).enabled
            && !isCreating
    }
}
