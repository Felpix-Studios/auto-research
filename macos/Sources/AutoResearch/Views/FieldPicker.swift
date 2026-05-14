import SwiftUI

struct FieldPicker: View {
    @Binding var selection: ResearchField
    @Binding var otherFieldText: String

    @FocusState private var otherFocused: Bool

    var body: some View {
        HStack(spacing: 8) {
            ForEach(ResearchField.creationCases) { field in
                if field == .other, selection == .other {
                    TextField("Other", text: $otherFieldText)
                        .textFieldStyle(.roundedBorder)
                        .focused($otherFocused)
                        .frame(minWidth: 120, maxWidth: 180)
                        .onAppear { otherFocused = true }
                        .onSubmit {
                            otherFieldText = otherFieldText.trimmingCharacters(in: .whitespacesAndNewlines)
                        }
                } else {
                    Button {
                        selection = field
                        if field == .other {
                            otherFocused = true
                        }
                    } label: {
                        Text(field.displayName)
                            .font(.callout)
                            .lineLimit(1)
                            .padding(.horizontal, 10)
                            .padding(.vertical, 6)
                            .frame(minHeight: 30)
                    }
                    .buttonStyle(.plain)
                    .contentShape(Rectangle())
                    .background(
                        RoundedRectangle(cornerRadius: 7)
                            .fill(selection == field ? Color.accentColor.opacity(0.12) : Color.clear)
                    )
                    .overlay(
                        RoundedRectangle(cornerRadius: 7)
                            .stroke(
                                selection == field ? Color.accentColor : Color.secondary.opacity(0.35),
                                lineWidth: selection == field ? 1.5 : 1
                            )
                    )
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .onChange(of: selection) { _, newValue in
            otherFocused = newValue == .other
        }
    }
}
