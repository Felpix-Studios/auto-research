import SwiftUI

enum MetricTileEmphasis {
    case neutral, success, warning, danger

    var valueColor: Color {
        switch self {
        case .neutral: return .primary
        case .success: return .green
        case .warning: return .orange
        case .danger: return .red
        }
    }
}

struct MetricTile: View {
    let icon: String
    let label: String
    let value: String
    var subtitle: String? = nil
    var monospacedValue: Bool = false
    var emphasis: MetricTileEmphasis = .neutral
    var helpText: String? = nil

    @State private var flashOpacity: Double = 0.06
    @State private var hasAppeared: Bool = false

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack(spacing: 6) {
                Image(systemName: icon)
                    .font(.callout)
                    .foregroundStyle(.secondary)
                    .frame(width: 16, alignment: .center)
                Text(label)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
            }
            valueText
            if let subtitle, !subtitle.isEmpty {
                Text(subtitle)
                    .font(.caption2)
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
                    .truncationMode(.tail)
            }
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 10)
        .frame(maxWidth: .infinity, minHeight: 72, alignment: .leading)
        .background(
            RoundedRectangle(cornerRadius: 10)
                .fill(Color.secondary.opacity(flashOpacity))
        )
        .onAppear { hasAppeared = true }
        .onChange(of: value) { _, _ in
            guard hasAppeared else { return }
            flash()
        }
        .help(helpText ?? "")
    }

    @ViewBuilder
    private var valueText: some View {
        if monospacedValue {
            Text(value)
                .font(.title3.weight(.semibold))
                .monospaced()
                .foregroundStyle(emphasis.valueColor)
                .lineLimit(1)
                .truncationMode(.tail)
        } else {
            Text(value)
                .font(.title3.weight(.semibold))
                .foregroundStyle(emphasis.valueColor)
                .lineLimit(1)
                .truncationMode(.tail)
        }
    }

    private func flash() {
        withAnimation(.easeOut(duration: 0.18)) {
            flashOpacity = 0.18
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.6) {
            withAnimation(.easeIn(duration: 0.4)) {
                flashOpacity = 0.06
            }
        }
    }
}
