import AppKit
import SwiftUI

struct ContentView: View {
    @EnvironmentObject var store: ThreadStore
    @EnvironmentObject var settings: AppSettings

    @State private var selection: ResearchThread.ID? = nil
    @State private var showingNewThread: Bool = false
    @State private var liveSidebarWidth: Double = 260
    @AppStorage("auto_research.sidebarWidth") private var sidebarWidth: Double = 260

    private let defaultSidebarWidth: Double = 260
    private let minSidebarWidth: Double = 200
    private let maxSidebarWidth: Double = 480
    private let preferredDetailWidth: Double = 420

    var body: some View {
        GeometryReader { geo in
            let effectiveMaxSidebarWidth = max(
                minSidebarWidth,
                min(maxSidebarWidth, Double(geo.size.width) - preferredDetailWidth)
            )
            HStack(spacing: 0) {
                Sidebar(selection: $selection, showingNewThread: $showingNewThread)
                    .frame(width: CGFloat(clampSidebarWidth(liveSidebarWidth, maxWidth: effectiveMaxSidebarWidth)))
                    .frame(maxHeight: .infinity)
                    .transaction { transaction in
                        transaction.animation = nil
                    }
                    .overlay(alignment: .trailing) {
                        SidebarResizeDivider(
                            liveWidth: $liveSidebarWidth,
                            storedWidth: $sidebarWidth,
                            minWidth: minSidebarWidth,
                            maxWidth: effectiveMaxSidebarWidth
                        )
                    }

                detail
                    .frame(minWidth: 0, maxWidth: .infinity, maxHeight: .infinity)
                    .clipped()
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .sheet(isPresented: $showingNewThread) {
            NewThreadSheet(isPresented: $showingNewThread, onCreated: { thread in
                selection = thread.id
            })
        }
        .onAppear {
            liveSidebarWidth = clampedStoredSidebarWidth
            sidebarWidth = clampedStoredSidebarWidth
            store.updateSelection(selection)
        }
        .onChange(of: sidebarWidth) { _, newValue in
            liveSidebarWidth = clampSidebarWidth(newValue, maxWidth: maxSidebarWidth)
        }
        .onChange(of: selection) { _, newValue in
            store.updateSelection(newValue)
        }
    }

    private var clampedStoredSidebarWidth: Double {
        clampSidebarWidth(sidebarWidth, maxWidth: maxSidebarWidth)
    }

    private func clampSidebarWidth(_ value: Double, maxWidth: Double) -> Double {
        min(max(value.isFinite ? value : defaultSidebarWidth, minSidebarWidth), maxWidth)
    }

    @ViewBuilder
    private var detail: some View {
        if let id = selection, let thread = store.threads.first(where: { $0.id == id }) {
            ThreadDetail(thread: thread)
        } else {
            ContentUnavailableView(
                "No Thread Selected",
                systemImage: "doc.text.magnifyingglass",
                description: Text("Pick a thread from the sidebar or create a new one.")
            )
        }
    }
}

private struct SidebarResizeDivider: View {
    @Binding var liveWidth: Double
    @Binding var storedWidth: Double
    let minWidth: Double
    let maxWidth: Double

    @State private var dragStartWidth: Double? = nil
    @State private var isHovering = false

    var body: some View {
        HStack(spacing: 0) {
            Spacer(minLength: 0)
            Rectangle()
                .fill(Color.secondary.opacity(0.18))
                .frame(width: 1)
        }
        .frame(width: 8)
        .contentShape(Rectangle())
        .gesture(
            DragGesture(minimumDistance: 0)
                .onChanged { value in
                    let start = dragStartWidth ?? liveWidth
                    dragStartWidth = start
                    var transaction = Transaction()
                    transaction.disablesAnimations = true
                    withTransaction(transaction) {
                        liveWidth = pixelRound(clamp(start + value.translation.width))
                    }
                }
                .onEnded { _ in
                    liveWidth = pixelRound(clamp(liveWidth))
                    storedWidth = liveWidth
                    dragStartWidth = nil
                }
        )
        .onHover { inside in
            if inside, !isHovering {
                NSCursor.resizeLeftRight.push()
            } else if !inside, isHovering {
                NSCursor.pop()
            }
            isHovering = inside
        }
        .onDisappear {
            if isHovering {
                NSCursor.pop()
                isHovering = false
            }
        }
    }

    private func clamp(_ value: Double) -> Double {
        min(max(value.isFinite ? value : minWidth, minWidth), maxWidth)
    }

    private func pixelRound(_ value: Double) -> Double {
        let scale = NSScreen.main?.backingScaleFactor ?? 2
        return (value * scale).rounded() / scale
    }
}
