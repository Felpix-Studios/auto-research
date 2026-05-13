import SwiftUI

struct StatRow: View {
    let label: String
    let value: String
    var monospaced: Bool = false

    var body: some View {
        HStack {
            Text(label)
                .foregroundStyle(.secondary)
            Spacer()
            Text(value)
                .font(.system(.body, design: monospaced ? .monospaced : .default))
        }
        .padding(.vertical, 2)
    }
}
