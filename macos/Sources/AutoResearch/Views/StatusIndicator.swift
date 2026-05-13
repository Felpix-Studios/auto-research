import SwiftUI

struct StatusIndicator: View {
    let status: ThreadStatus
    var diameter: CGFloat = 10

    @State private var pulse: Bool = false
    private var shouldPulse: Bool { status == .running || status == .pausing }

    var body: some View {
        Circle()
            .fill(status.color)
            .frame(width: diameter, height: diameter)
            .scaleEffect(shouldPulse && pulse ? 1.15 : (shouldPulse ? 0.85 : 1.0))
            .animation(
                shouldPulse
                    ? .easeInOut(duration: 0.9).repeatForever(autoreverses: true)
                    : nil,
                value: pulse
            )
            .onAppear {
                if shouldPulse {
                    pulse = true
                }
            }
            .accessibilityLabel(Text(status.label))
    }
}
