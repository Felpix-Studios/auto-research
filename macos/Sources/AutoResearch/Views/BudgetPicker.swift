import SwiftUI

struct BudgetPicker: View {
    @Binding var selection: BudgetMode

    var body: some View {
        HStack(spacing: 12) {
            ForEach(BudgetMode.allCases) { mode in
                card(mode)
            }
        }
    }

    private func card(_ mode: BudgetMode) -> some View {
        Button(action: { selection = mode }) {
            VStack(alignment: .leading, spacing: 4) {
                Text(mode.displayName).bold()
                Text(mode.description)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
                Text(mode.costHint)
                    .font(.caption2)
                    .foregroundStyle(.tertiary)
            }
            .padding(12)
            .frame(minWidth: 180, alignment: .leading)
            .background(
                RoundedRectangle(cornerRadius: 8)
                    .fill(selection == mode ? Color.accentColor.opacity(0.15) : Color.clear)
            )
            .overlay(
                RoundedRectangle(cornerRadius: 8)
                    .stroke(
                        selection == mode ? Color.accentColor : Color.secondary.opacity(0.3),
                        lineWidth: selection == mode ? 2 : 1
                    )
            )
        }
        .buttonStyle(.plain)
    }
}
