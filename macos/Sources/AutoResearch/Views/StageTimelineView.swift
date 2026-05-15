import SwiftUI

/// Vertical timeline of engine stages. Replaces the older horizontal
/// breadcrumb. Loop stages (analysis_loop, manuscript_review_loop) expand to
/// show per-round Claude call sub-rows extracted from the event
/// stream.
struct StageTimelineView: View {
    let status: ThreadStatus
    let currentStage: String?
    let stagesCompleted: [String]
    let events: [EngineEvent]

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            ForEach(Array(StageCatalog.all.enumerated()), id: \.element.id) { index, stage in
                StageTimelineRow(
                    stage: stage,
                    isLastStage: index == StageCatalog.all.count - 1,
                    rowStatus: rowStatus(for: stage),
                    durationSeconds: durationSeconds(for: stage),
                    subRounds: subRounds(for: stage)
                )
            }
        }
    }

    // MARK: - Per-stage derivation

    private func rowStatus(for stage: StageInfo) -> StageStatus {
        let base = StageCatalog.status(
            for: stage,
            currentStage: currentStage,
            stagesCompleted: stagesCompleted
        )
        // If the engine failed while this stage was the active stage,
        // surface that as `.failed` rather than `.running`.
        if base == .running, status == .failed {
            return .failed
        }
        return base
    }

    /// Pull the most recent `stage_end` duration for this stage. Loop stages
    /// also accept the overall loop key (not the per-round sub-stage names).
    private func durationSeconds(for stage: StageInfo) -> Double? {
        for event in events.reversed() {
            guard event.type == "stage_end" else { continue }
            guard let name = event.stage else { continue }
            if stage.matches(name) {
                return event.durationSeconds
            }
        }
        return nil
    }

    /// For a loop stage, materialize the sequence of sub-rounds from
    /// Claude start events whose `stage` matches one of the loop's
    /// prefix patterns. Returns an empty list for non-loop stages or before
    /// any rounds have started.
    private func subRounds(for stage: StageInfo) -> [LoopSubRound] {
        guard stage.isLoop, !stage.loopInvocationPrefixes.isEmpty else {
            return []
        }
        var rounds: [LoopSubRound] = []
        var occurrenceByStage: [String: Int] = [:]
        for event in events {
            guard let name = event.stage else { continue }
            guard Self.isClaudeStart(event) else { continue }
            guard let prefix = stage.loopInvocationPrefixes.first(where: {
                Self.matchesLoopSubRound(name: name, prefix: $0)
            }) else { continue }
            let occurrence = (occurrenceByStage[name] ?? 0) + 1
            occurrenceByStage[name] = occurrence
            let duration = Self.durationForInvocation(stageName: name, after: event, in: events)
            rounds.append(
                LoopSubRound(
                    id: "\(name)#\(occurrence)",
                    stage: name,
                    label: Self.subRoundLabel(for: name, prefix: prefix),
                    durationSeconds: duration
                )
            )
        }
        return rounds
    }

    /// Loop sub-round stage names follow the pattern
    /// `^<prefix>(_r\d+|_backtrack.*)?$`.
    static func matchesLoopSubRound(name: String, prefix: String) -> Bool {
        guard name.hasPrefix(prefix) else { return false }
        let suffix = String(name.dropFirst(prefix.count))
        if suffix.isEmpty { return true }
        if suffix.hasPrefix("_backtrack") { return true }
        if suffix.hasPrefix("_r"), suffix.count > 2 {
            let digits = suffix.dropFirst(2)
            return !digits.isEmpty && digits.allSatisfy(\.isNumber)
        }
        return false
    }

    /// Match the closest following Claude finish event for the same stage name,
    /// which carries `duration_s`.
    static func durationForInvocation(
        stageName: String,
        after invocation: EngineEvent,
        in events: [EngineEvent]
    ) -> Double? {
        guard let invocationIdx = events.firstIndex(of: invocation) else { return nil }
        var idx = events.index(after: invocationIdx)
        while idx < events.endIndex {
            let candidate = events[idx]
            if isClaudeFinish(candidate), candidate.stage == stageName {
                return candidate.durationSeconds
            }
            // Stop searching once we've crossed into another Claude start event
            // for the same loop stage — durations belong to the nearest pair.
            if isClaudeStart(candidate), candidate.stage == stageName {
                return nil
            }
            idx = events.index(after: idx)
        }
        return nil
    }

    private static func isClaudeStart(_ event: EngineEvent) -> Bool {
        event.type == "claude_invocation" || event.type == "claude_call_started"
    }

    private static func isClaudeFinish(_ event: EngineEvent) -> Bool {
        event.type == "claude_done" || event.type == "claude_call_finished"
    }

    static func subRoundLabel(for stageName: String, prefix: String) -> String {
        let suffix = String(stageName.dropFirst(prefix.count))
        if suffix.isEmpty {
            return prettify(prefix)
        }
        if suffix.hasPrefix("_backtrack") {
            // e.g. "_backtrack_r1" -> "Backtrack · r1"
            let tail = String(suffix.dropFirst("_backtrack".count))
            if tail.hasPrefix("_r"), tail.count > 2 {
                return "Backtrack · r\(tail.dropFirst(2))"
            }
            return "Backtrack"
        }
        if suffix.hasPrefix("_r") {
            return "Round \(suffix.dropFirst(2))"
        }
        return stageName
    }

    private static func prettify(_ token: String) -> String {
        token
            .split(separator: "_")
            .map { $0.prefix(1).uppercased() + $0.dropFirst() }
            .joined(separator: " ")
    }
}

/// One sub-round entry under a loop stage.
struct LoopSubRound: Hashable, Identifiable {
    let id: String
    let stage: String
    let label: String
    let durationSeconds: Double?
}

// MARK: - Row

private struct StageTimelineRow: View {
    let stage: StageInfo
    let isLastStage: Bool
    let rowStatus: StageStatus
    let durationSeconds: Double?
    let subRounds: [LoopSubRound]

    @State private var isExpanded: Bool = true

    var body: some View {
        if stage.isLoop, !subRounds.isEmpty {
            DisclosureGroup(isExpanded: $isExpanded) {
                VStack(alignment: .leading, spacing: 4) {
                    ForEach(subRounds) { round in
                        LoopSubRoundRow(round: round)
                    }
                }
                .padding(.leading, 26)
                .padding(.top, 4)
            } label: {
                primaryRow
            }
            .accentColor(.secondary)
        } else {
            primaryRow
        }
    }

    private var primaryRow: some View {
        HStack(alignment: .center, spacing: 10) {
            StageStatusIcon(status: rowStatus)
                .frame(width: 16, height: 16)

            Text(stage.displayName)
                .font(.callout)
                .foregroundStyle(labelColor)
                .lineLimit(1)

            Spacer(minLength: 8)

            trailingText
                .font(.caption)
                .foregroundStyle(.secondary)
                .monospacedDigit()
        }
        .padding(.vertical, 2)
        .contentShape(Rectangle())
        .accessibilityElement(children: .combine)
        .accessibilityLabel(Text("\(stage.displayName), \(accessibilityStatus)"))
    }

    @ViewBuilder
    private var trailingText: some View {
        switch rowStatus {
        case .running:
            RunningElapsedLabel()
        case .completed:
            if let seconds = durationSeconds {
                Text(formatDuration(seconds))
            } else {
                Text("done")
            }
        case .failed:
            Text("failed")
                .foregroundStyle(.red)
        case .skipped:
            Text("skipped")
        case .pending:
            EmptyView()
        }
    }

    private var labelColor: Color {
        switch rowStatus {
        case .running: return .primary
        case .completed: return .primary
        case .failed: return .red
        case .skipped: return .secondary
        case .pending: return .secondary
        }
    }

    private var accessibilityStatus: String {
        switch rowStatus {
        case .pending: return "pending"
        case .running: return "running"
        case .completed: return "completed"
        case .failed: return "failed"
        case .skipped: return "skipped"
        }
    }
}

// MARK: - Sub-round row

private struct LoopSubRoundRow: View {
    let round: LoopSubRound

    var body: some View {
        HStack(alignment: .center, spacing: 8) {
            Circle()
                .fill(Color.secondary.opacity(0.4))
                .frame(width: 5, height: 5)
            Text(round.label)
                .font(.caption)
                .foregroundStyle(.secondary)
            Spacer(minLength: 6)
            if let seconds = round.durationSeconds {
                Text(formatDuration(seconds))
                    .font(.caption2)
                    .foregroundStyle(.secondary)
                    .monospacedDigit()
            }
        }
    }
}

// MARK: - Status icon

private struct StageStatusIcon: View {
    let status: StageStatus

    @State private var spin: Double = 0

    var body: some View {
        switch status {
        case .completed:
            Image(systemName: "checkmark.circle.fill")
                .foregroundStyle(.green)
        case .running:
            Image(systemName: "arrow.triangle.2.circlepath")
                .foregroundStyle(Color.accentColor)
                .rotationEffect(.degrees(spin))
                .onAppear {
                    spin = 0
                    withAnimation(.linear(duration: 1.6).repeatForever(autoreverses: false)) {
                        spin = 360
                    }
                }
        case .failed:
            Image(systemName: "xmark.circle.fill")
                .foregroundStyle(.red)
        case .skipped:
            Image(systemName: "minus.circle")
                .foregroundStyle(.secondary)
        case .pending:
            Image(systemName: "circle")
                .foregroundStyle(.secondary.opacity(0.6))
        }
    }
}

// MARK: - Running elapsed timer

/// Ticking "running 2m 17s" label that updates every second without forcing
/// a parent rerender.
private struct RunningElapsedLabel: View {
    let startedAt: Date = Date()

    var body: some View {
        TimelineView(.periodic(from: startedAt, by: 1)) { context in
            let elapsed = max(0, context.date.timeIntervalSince(startedAt))
            Text("running \(formatDuration(elapsed))")
                .foregroundStyle(Color.accentColor)
        }
    }
}

// MARK: - Duration formatting

private func formatDuration(_ seconds: Double) -> String {
    if seconds.isNaN || seconds.isInfinite || seconds < 0 {
        return "—"
    }
    if seconds < 60 {
        return "\(Int(seconds.rounded()))s"
    }
    let total = Int(seconds.rounded())
    let minutes = total / 60
    let secs = total % 60
    return "\(minutes)m \(secs)s"
}
