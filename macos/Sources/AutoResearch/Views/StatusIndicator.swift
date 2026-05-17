import SwiftUI

struct StatusIndicator: View {
    let status: ThreadStatus
    var diameter: CGFloat = 10

    var body: some View {
        Circle()
            .fill(status.color)
            .frame(width: diameter, height: diameter)
            .accessibilityLabel(Text(status.label))
    }
}
