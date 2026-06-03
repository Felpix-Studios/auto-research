import SwiftUI

struct FlowLayout: Layout {
    var horizontalSpacing: CGFloat = 8
    var verticalSpacing: CGFloat = 8

    func sizeThatFits(
        proposal: ProposedViewSize,
        subviews: Subviews,
        cache: inout ()
    ) -> CGSize {
        let rows = measuredRows(
            subviews: subviews,
            maxWidth: finiteWidth(proposal.width)
        )
        return size(for: rows, proposedWidth: finiteWidth(proposal.width))
    }

    func placeSubviews(
        in bounds: CGRect,
        proposal: ProposedViewSize,
        subviews: Subviews,
        cache: inout ()
    ) {
        let rows = measuredRows(subviews: subviews, maxWidth: bounds.width)
        var y = bounds.minY
        for row in rows {
            var x = bounds.minX
            for item in row.items {
                subviews[item.index].place(
                    at: CGPoint(x: x, y: y),
                    anchor: .topLeading,
                    proposal: ProposedViewSize(width: item.size.width, height: item.size.height)
                )
                x += item.size.width + horizontalSpacing
            }
            y += row.height + verticalSpacing
        }
    }

    private func measuredRows(subviews: Subviews, maxWidth: CGFloat?) -> [FlowRow] {
        var rows: [FlowRow] = []
        var current = FlowRow()

        for index in subviews.indices {
            let size = measuredSize(for: subviews[index], maxWidth: maxWidth)
            let item = FlowItem(index: index, size: size)
            let nextWidth = current.items.isEmpty
                ? size.width
                : current.width + horizontalSpacing + size.width

            if maxWidth == nil, !current.items.isEmpty {
                rows.append(current)
                current = FlowRow()
            } else if let maxWidth, !current.items.isEmpty, nextWidth > maxWidth {
                rows.append(current)
                current = FlowRow()
            }

            current.append(item, spacing: horizontalSpacing)
        }

        if !current.items.isEmpty {
            rows.append(current)
        }
        return rows
    }

    private func measuredSize(for subview: LayoutSubview, maxWidth: CGFloat?) -> CGSize {
        guard let maxWidth else {
            return subview.sizeThatFits(.unspecified)
        }
        let proposed = subview.sizeThatFits(ProposedViewSize(width: maxWidth, height: nil))
        return CGSize(width: min(max(0, proposed.width), maxWidth), height: proposed.height)
    }

    private func size(for rows: [FlowRow], proposedWidth: CGFloat?) -> CGSize {
        let width = proposedWidth ?? rows.map(\.width).max() ?? 0
        let heights = rows.map(\.height).reduce(0, +)
        let spacing = rows.isEmpty ? 0 : verticalSpacing * CGFloat(rows.count - 1)
        return CGSize(width: width, height: heights + spacing)
    }

    private func finiteWidth(_ width: CGFloat?) -> CGFloat? {
        guard let width, width.isFinite, width > 0 else { return nil }
        return width
    }
}

private struct FlowItem {
    let index: Int
    let size: CGSize
}

private struct FlowRow {
    var items: [FlowItem] = []
    var width: CGFloat = 0
    var height: CGFloat = 0

    mutating func append(_ item: FlowItem, spacing: CGFloat) {
        if items.isEmpty {
            width = item.size.width
        } else {
            width += spacing + item.size.width
        }
        height = max(height, item.size.height)
        items.append(item)
    }
}
