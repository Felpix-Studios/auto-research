import SwiftUI

struct EventListView: View {
    let events: [EngineEvent]

    var body: some View {
        ScrollView {
            LazyVStack(alignment: .leading, spacing: 3) {
                ForEach(events) { event in
                    row(event)
                }
            }
            .padding(8)
        }
    }

    private func row(_ event: EngineEvent) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Text(shortTime(event.ts))
                .font(.caption2)
                .foregroundStyle(.secondary)
                .monospaced()
                .frame(width: 60, alignment: .leading)
            Text(event.oneLineSummary)
                .font(.system(.callout, design: .monospaced))
                .foregroundStyle(
                    event.type == "error" && (event.fatal ?? false)
                        ? Color.red
                        : Color.primary
                )
                .fixedSize(horizontal: false, vertical: true)
            Spacer(minLength: 0)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func shortTime(_ ts: String) -> String {
        guard let tRange = ts.range(of: "T") else {
            return ts
        }
        let afterT = ts[tRange.upperBound...]
        if let dotRange = afterT.range(of: ".") {
            return String(afterT[..<dotRange.lowerBound])
        }
        if let zRange = afterT.range(of: "Z") {
            return String(afterT[..<zRange.lowerBound])
        }
        return String(ts.suffix(8))
    }
}
