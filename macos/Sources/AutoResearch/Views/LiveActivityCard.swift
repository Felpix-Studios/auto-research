import AppKit
import SwiftUI

/// A live progress card for an in-flight `claude -p` subprocess.
///
/// Shown from control/live_activity.json for new runs, with an event-scan
/// fallback for old logs that persisted mid-call events.
/// Renders nothing (EmptyView) when no claude call is currently in flight.
struct LiveActivityCard: View {
    let events: [EngineEvent]
    let liveActivity: LiveActivityDisk?
    let currentStage: String?
    let status: ThreadStatus
    let workspaceURL: URL

    var body: some View {
        if let activity = sidecarActivity ?? activeActivity {
            content(activity)
        } else {
            EmptyView()
        }
    }

    // MARK: - Active-activity detection

    private struct ActiveActivity {
        let stage: String
        let invocationDate: Date?
        let promptPreview: String?
        let tracePath: String?
        let lastText: String?
        let lastToolName: String?
        let lastToolInput: String?
        let lastSubagentLabel: String?
        let lastSubagentPreview: String?
        let lastMidCallKind: MidCallKind
        let toolCalls: Int
        let retryAttempt: Int?
    }

    private enum MidCallKind {
        case none
        case tool
        case subagent
    }

    private var sidecarActivity: ActiveActivity? {
        guard status == .running || status == .starting else { return nil }
        guard let liveActivity, liveActivity.active != false else { return nil }
        guard let stage = liveActivity.stage ?? currentStage else { return nil }
        let hasTool = !(liveActivity.lastToolName ?? "").isEmpty
        return ActiveActivity(
            stage: stage,
            invocationDate: liveActivity.startedAtDate,
            promptPreview: nil,
            tracePath: liveActivity.tracePath,
            lastText: liveActivity.lastTextExcerpt,
            lastToolName: liveActivity.lastToolName,
            lastToolInput: liveActivity.lastToolPreview,
            lastSubagentLabel: nil,
            lastSubagentPreview: nil,
            lastMidCallKind: hasTool ? .tool : .none,
            toolCalls: liveActivity.toolCalls ?? 0,
            retryAttempt: liveActivity.attempt
        )
    }

    /// Walk events in reverse to find the most recent Claude start event. If a
    /// matching finish event (same stage) comes after it, the call is finished.
    /// Otherwise scan forward to aggregate the latest text/tool/subagent/progress.
    private var activeActivity: ActiveActivity? {
        guard status == .running || status == .starting else { return nil }
        guard !events.isEmpty else { return nil }

        // Locate the latest Claude start matching the current stage (or the
        // latest overall, as a fallback).
        var invocationIndex: Int? = nil
        if let stage = currentStage {
            for i in stride(from: events.count - 1, through: 0, by: -1) {
                let e = events[i]
                if Self.isClaudeStart(e) && e.stage == stage {
                    invocationIndex = i
                    break
                }
            }
        }
        if invocationIndex == nil {
            for i in stride(from: events.count - 1, through: 0, by: -1) {
                if Self.isClaudeStart(events[i]) {
                    invocationIndex = i
                    break
                }
            }
        }
        guard let invIdx = invocationIndex else { return nil }
        let invocation = events[invIdx]
        guard let stage = invocation.stage else { return nil }

        // Confirm no matching Claude finish has arrived since.
        if invIdx + 1 < events.count {
            for j in (invIdx + 1)..<events.count {
                let e = events[j]
                if Self.isClaudeFinish(e) && (e.stage == stage || e.stage == nil) {
                    return nil
                }
            }
        }

        // Aggregate the most-recent mid-call details and the running tool count.
        var lastText: String? = nil
        var lastToolName: String? = nil
        var lastToolInput: String? = nil
        var lastSubagentLabel: String? = nil
        var lastSubagentPreview: String? = nil
        var lastMidCallKind: MidCallKind = .none
        var progressToolCalls: Int? = nil
        var localToolCount: Int = 0
        var retryAttempt: Int? = invocation.retryAttempt

        let tail = (invIdx + 1 < events.count) ? Array(events[(invIdx + 1)..<events.count]) : []
        for e in tail {
            // Only track events for this stage (some events may lack a stage; trust those too).
            if let s = e.stage, s != stage { continue }
            switch e.type {
            case "claude_text":
                if let x = e.excerpt, !x.isEmpty {
                    lastText = x
                }
            case "claude_tool_call":
                localToolCount += 1
                if let name = e.toolName, !name.isEmpty {
                    lastToolName = name
                    lastToolInput = e.toolInputPreview
                    lastMidCallKind = .tool
                }
            case "claude_subagent":
                if let label = e.subagentLabel, !label.isEmpty {
                    lastSubagentLabel = label
                    lastSubagentPreview = e.promptPreview
                    lastMidCallKind = .subagent
                }
            case "claude_progress":
                if let n = e.toolCallsCount {
                    progressToolCalls = n
                }
            case "claude_retry":
                if let n = e.retryAttempt {
                    retryAttempt = n
                }
            default:
                break
            }
        }

        let toolCalls = progressToolCalls ?? localToolCount

        return ActiveActivity(
            stage: stage,
            invocationDate: invocation.date,
            promptPreview: invocation.promptPreview,
            tracePath: invocation.tracePath,
            lastText: lastText,
            lastToolName: lastToolName,
            lastToolInput: lastToolInput,
            lastSubagentLabel: lastSubagentLabel,
            lastSubagentPreview: lastSubagentPreview,
            lastMidCallKind: lastMidCallKind,
            toolCalls: toolCalls,
            retryAttempt: retryAttempt
        )
    }

    private static func isClaudeStart(_ event: EngineEvent) -> Bool {
        event.type == "claude_invocation" || event.type == "claude_call_started"
    }

    private static func isClaudeFinish(_ event: EngineEvent) -> Bool {
        event.type == "claude_done" || event.type == "claude_call_finished"
    }

    // MARK: - Content

    @ViewBuilder
    private func content(_ activity: ActiveActivity) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            header(activity)

            if let preview = activity.promptPreview, !preview.isEmpty {
                Text(preview)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
                    .truncationMode(.tail)
            }

            if let excerpt = activity.lastText, !excerpt.isEmpty {
                Text(excerpt)
                    .font(.caption)
                    .italic()
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
                    .truncationMode(.tail)
            }

            actionRow(activity)

            footerRow(activity)
        }
        .padding(14)
        .background(
            RoundedRectangle(cornerRadius: 12)
                .fill(Color.accentColor.opacity(0.05))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 12)
                .stroke(Color.accentColor.opacity(0.25), lineWidth: 1)
        )
    }

    // MARK: - Header

    @ViewBuilder
    private func header(_ activity: ActiveActivity) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            spinningIcon
                .alignmentGuide(.firstTextBaseline) { $0[VerticalAlignment.center] }

            Text("\u{25B6} \(stageDisplayName(activity.stage))")
                .font(.subheadline.weight(.semibold))
                .foregroundStyle(.primary)

            if let attempt = activity.retryAttempt, attempt > 1 {
                attemptBadge(attempt)
            }

            Spacer(minLength: 0)

            elapsedTimer(start: activity.invocationDate)
        }
    }

    @State private var spin: Double = 0

    private var spinningIcon: some View {
        Image(systemName: "arrow.triangle.2.circlepath")
            .font(.callout)
            .foregroundStyle(Color.accentColor)
            .rotationEffect(.degrees(spin))
            .onAppear {
                withAnimation(.linear(duration: 2.0).repeatForever(autoreverses: false)) {
                    spin = 360
                }
            }
    }

    private func attemptBadge(_ attempt: Int) -> some View {
        Text("attempt #\(attempt)")
            .font(.caption2.weight(.semibold))
            .foregroundStyle(.orange)
            .padding(.horizontal, 6)
            .padding(.vertical, 2)
            .background(
                Capsule().fill(Color.orange.opacity(0.15))
            )
    }

    @ViewBuilder
    private func elapsedTimer(start: Date?) -> some View {
        if let start {
            TimelineView(.periodic(from: start, by: 1.0)) { context in
                Text(formatElapsed(seconds: context.date.timeIntervalSince(start)))
                    .font(.caption.weight(.medium))
                    .monospacedDigit()
                    .foregroundStyle(.secondary)
            }
        }
    }

    private func formatElapsed(seconds: Double) -> String {
        let total = max(0, Int(seconds))
        if total < 60 {
            return "\(total)s"
        }
        let m = total / 60
        let s = total % 60
        return "\(m)m \(s)s"
    }

    // MARK: - Action row (last tool / subagent)

    @ViewBuilder
    private func actionRow(_ activity: ActiveActivity) -> some View {
        switch activity.lastMidCallKind {
        case .tool:
            if let name = activity.lastToolName {
                HStack(alignment: .firstTextBaseline, spacing: 6) {
                    Image(systemName: "wrench.and.screwdriver")
                        .font(.caption)
                        .foregroundStyle(Color.accentColor)
                    Text(toolLine(name: name, input: activity.lastToolInput))
                        .font(.caption)
                        .foregroundStyle(.primary)
                        .lineLimit(1)
                        .truncationMode(.tail)
                }
            }
        case .subagent:
            if let label = activity.lastSubagentLabel {
                HStack(alignment: .firstTextBaseline, spacing: 6) {
                    Image(systemName: "person.2")
                        .font(.caption)
                        .foregroundStyle(Color.accentColor)
                    Text(subagentLine(label: label, preview: activity.lastSubagentPreview))
                        .font(.caption)
                        .foregroundStyle(.primary)
                        .lineLimit(1)
                        .truncationMode(.tail)
                }
            }
        case .none:
            EmptyView()
        }
    }

    private func toolLine(name: String, input: String?) -> String {
        guard let input, !input.isEmpty else { return name }
        return "\(name) \u{00B7} \(input)"
    }

    private func subagentLine(label: String, preview: String?) -> String {
        let head = "Task \u{00B7} \(label)"
        guard let preview, !preview.isEmpty else { return head }
        return "\(head): \(preview)"
    }

    // MARK: - Footer (tool count + trace link)

    @ViewBuilder
    private func footerRow(_ activity: ActiveActivity) -> some View {
        HStack(spacing: 8) {
            Text(toolCountLabel(activity.toolCalls))
                .font(.caption2)
                .foregroundStyle(.secondary)

            Spacer(minLength: 0)

            if let trace = activity.tracePath, !trace.isEmpty {
                showTraceLink(trace: trace)
            }
        }
    }

    private func toolCountLabel(_ n: Int) -> String {
        n == 1 ? "1 tool call so far" : "\(n) tool calls so far"
    }

    /// Resolve a stage key (canonical or legacy alias) to a user-friendly label.
    /// Falls back to a title-cased version of the underlying key.
    private func stageDisplayName(_ stage: String) -> String {
        if let info = StageCatalog.info(for: stage) {
            return info.displayName
        }
        return stage
            .split(separator: "_")
            .map { $0.prefix(1).uppercased() + $0.dropFirst() }
            .joined(separator: " ")
    }

    private func showTraceLink(trace: String) -> some View {
        TraceLink(trace: trace, workspaceURL: workspaceURL)
    }
}

// MARK: - Trace link button

private struct TraceLink: View {
    let trace: String
    let workspaceURL: URL
    @State private var hovering = false

    var body: some View {
        Label("Show trace", systemImage: "folder")
            .font(.caption)
            .foregroundStyle(Color.accentColor)
            .underline(hovering)
            .padding(.horizontal, 4)
            .padding(.vertical, 2)
            .background(hovering ? Color.accentColor.opacity(0.10) : Color.clear)
            .clipShape(RoundedRectangle(cornerRadius: 4))
            .help("Click to reveal the trace folder in Finder.")
            .onHover { inside in
                hovering = inside
                if inside {
                    NSCursor.pointingHand.push()
                } else {
                    NSCursor.pop()
                }
            }
            .onTapGesture {
                let url = trace.hasPrefix("/")
                    ? URL(fileURLWithPath: trace)
                    : workspaceURL.appendingPathComponent(trace)
                NSWorkspace.shared.activateFileViewerSelecting([url])
            }
    }
}
