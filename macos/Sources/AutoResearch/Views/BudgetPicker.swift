import SwiftUI

struct BudgetPicker: View {
    @Binding var selection: BudgetMode
    var costEstimates: [BudgetMode: String] = [:]

    var body: some View {
        VStack(spacing: 8) {
            ForEach(BudgetMode.allCases) { mode in
                row(mode)
            }
        }
        .animation(.easeInOut(duration: 0.15), value: selection)
    }

    private func row(_ mode: BudgetMode) -> some View {
        let isSelected = selection == mode
        let cost = costEstimates[mode] ?? mode.summary.cost
        return Button(action: { selection = mode }) {
            HStack(alignment: .top, spacing: 10) {
                Image(systemName: isSelected ? "checkmark.circle.fill" : "circle")
                    .font(.system(size: 16, weight: .semibold))
                    .foregroundStyle(isSelected ? Color.accentColor : Color.secondary)
                    .frame(width: 20, height: 20)

                VStack(alignment: .leading, spacing: 4) {
                    HStack(alignment: .firstTextBaseline, spacing: 8) {
                        Text(mode.displayName)
                            .font(.headline)
                        Text(mode.tagline)
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                    Text("\(mode.summary.librarians) · \(mode.summary.qaRounds) · \(mode.summary.wallTime) · \(cost)")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                    Text(mode.summary.litReviewPlan)
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                    Text(mode.summary.rigor)
                        .font(.caption2)
                        .foregroundStyle(.tertiary)
                        .fixedSize(horizontal: false, vertical: true)
                }
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .padding(.horizontal, 10)
            .padding(.vertical, 8)
            .frame(maxWidth: .infinity, alignment: .leading)
            .contentShape(Rectangle())
            .background(
                RoundedRectangle(cornerRadius: 8)
                    .fill(isSelected ? Color.accentColor.opacity(0.10) : Color.clear)
            )
            .overlay(
                RoundedRectangle(cornerRadius: 8)
                    .stroke(
                        isSelected ? Color.accentColor : Color.secondary.opacity(0.3),
                        lineWidth: isSelected ? 2 : 1
                    )
            )
        }
        .buttonStyle(.plain)
    }
}
