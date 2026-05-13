import SwiftUI

struct StatusIndicator: View {
    let status: ThreadStatus
    var diameter: CGFloat = 10

    @State private var pulse: Bool = false

    var body: some View {
        Circle()
            .fill(status.color)
            .frame(width: diameter, height: diameter)
            .scaleEffect(status == .running && pulse ? 1.15 : (status == .running ? 0.85 : 1.0))
            .animation(
                status == .running
                    ? .easeInOut(duration: 0.9).repeatForever(autoreverses: true)
                    : nil,
                value: pulse
            )
            .onAppear {
                if status == .running {
                    pulse = true
                }
            }
            .accessibilityLabel(Text(status.label))
    }
}
