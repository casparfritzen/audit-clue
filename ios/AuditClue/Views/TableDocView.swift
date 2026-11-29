// TableDocView.swift
// CSV view (`kind: "table"`), ported from `frontend/src/components/docview/TableDocView.tsx`.
// A Cortea change history renders as a chronological list with inline old → new diffs; other
// tables render as a native grid with row numbers (up to four columns) or as stacked records
// (wider tables), so no pane needs horizontal scrolling. Rows that contain a verified quote get
// a rose accent bar. A truncation banner appears when the server capped the rows.

import SwiftUI

/// Renders a CSV exhibit.
struct TableDocView: View {
    @Environment(WorkbenchStore.self) private var store
    @Environment(WorkbenchUIState.self) private var ui
    let view: TableView
    let lead: LeadDetail
    let quotes: [IndexedQuote]
    let activeQuoteIndex: Int?
    let zoom: Double

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            let meta = view.meta.filter { $0.key != "Document" && !$0.key.isEmpty }
            if !meta.isEmpty {
                VStack(alignment: .leading, spacing: 4) {
                    ForEach(Array(meta.enumerated()), id: \.offset) { _, pair in
                        HStack(alignment: .firstTextBaseline, spacing: 10) {
                            Text(verbatim: pair.key).font(.system(size: size(13))).foregroundStyle(Theme.ink3)
                                .frame(width: 120 * zoom, alignment: .leading)
                            Text(verbatim: pair.value).font(.system(size: size(13))).foregroundStyle(Theme.ink)
                        }
                    }
                }
            }
            if view.truncated {
                Banner(tone: .warn, title: "Rows truncated",
                       detail: "The server capped this file at \(view.rows.count) rows. Rows below the cap are not shown.")
            }
            if view.rows.isEmpty {
                Text("The file has a header and 0 rows.").font(.system(size: 14)).foregroundStyle(Theme.ink3)
            } else if DocHelpers.isChangeHistory(view) {
                changeHistory
            } else if view.columns.count <= 4 {
                grid
            } else {
                records
            }
        }
    }

    private func size(_ base: CGFloat) -> CGFloat { base * zoom }

    private func cell(_ row: [String], _ index: Int) -> String {
        index >= 0 && index < row.count ? row[index] : ""
    }

    private func column(_ name: String) -> Int { view.columns.firstIndex(of: name) ?? -1 }

    private func accent(_ matches: [Int]) -> some View {
        let active = activeQuoteIndex.map(matches.contains) ?? false
        return Rectangle().fill(matches.isEmpty ? Color.clear : Theme.roseInk).frame(width: active ? 4 : 3)
    }

    private func anchor(_ matches: [Int], fallback: String) -> String {
        matches.first.map { "quote-\($0)" } ?? fallback
    }

    // MARK: Change history

    private var changeHistory: some View {
        let at = column("Changed at"), by = column("Changed by"), record = column("Record"), field = column("Field")
        let old = column("Old value"), new = column("New value")
        let entryNumbers = Set(lead.entries.map(\.entryNumber))
        return VStack(alignment: .leading, spacing: 0) {
            ForEach(Array(view.rows.enumerated()), id: \.offset) { index, row in
                let matches = Highlight.rowMatches(row, quotes: quotes)
                let person = DocHelpers.personLabel(cell(row, by))
                let isActor = lead.namedActor.map { $0.name == person.name } ?? false
                let diff = DocHelpers.inlineDiff(cell(row, old), cell(row, new))
                let recordText = cell(row, record)
                VStack(alignment: .leading, spacing: 5) {
                    HStack(alignment: .firstTextBaseline, spacing: 6) {
                        Text(verbatim: cell(row, at)).font(Theme.mono(size(12))).foregroundStyle(Theme.ink3)
                        Spacer(minLength: 4)
                        Text(verbatim: "#\(index + 1)").font(Theme.mono(12)).foregroundStyle(Theme.ink3)
                    }
                    HStack(alignment: .firstTextBaseline, spacing: 6) {
                        HighlightedText.make(person.name, quotes: quotes, activeQuoteIndex: activeQuoteIndex)
                            .font(.system(size: size(14), weight: .semibold)).foregroundStyle(Theme.ink)
                        if !person.id.isEmpty {
                            Text(verbatim: "#\(person.id)").font(Theme.mono(size(12))).foregroundStyle(Theme.ink2)
                        }
                        if isActor {
                            Text(store.dataset == .final ? "Named actor" : "Proven actor")
                                .font(.system(size: 12, weight: .medium)).foregroundStyle(Theme.roseInk)
                                .padding(.horizontal, 5).padding(.vertical, 1)
                                .background(Theme.roseRow, in: RoundedRectangle(cornerRadius: 4))
                        }
                    }
                    HStack(spacing: 4) {
                        if entryNumbers.contains(recordText) {
                            Button(recordText) { ui.jumpToEntry(recordText, lead: lead, dataset: store.dataset) }
                                .font(Theme.mono(size(12), weight: .medium))
                                .foregroundStyle(Theme.roseInk)
                        } else {
                            Text(verbatim: recordText).font(Theme.mono(size(12))).foregroundStyle(Theme.ink2)
                        }
                        Text(verbatim: "· \(cell(row, field))").font(.system(size: size(13))).foregroundStyle(Theme.ink2)
                    }
                    diffText(diff)
                        .font(Theme.mono(size(13)))
                        .fixedSize(horizontal: false, vertical: true)
                }
                .padding(.vertical, 10)
                .padding(.leading, 12)
                .padding(.trailing, 4)
                .background(matches.isEmpty ? Color.clear : Theme.roseRow)
                .overlay(alignment: .leading) { accent(matches) }
                .id(anchor(matches, fallback: "row-\(index)"))
                Divider()
            }
        }
    }

    private func diffText(_ diff: InlineDiff) -> Text {
        var removed = AttributedString(diff.removed.isEmpty ? "∅" : diff.removed)
        removed.strikethroughStyle = .single
        removed.foregroundColor = Theme.bad
        var added = AttributedString(diff.added.isEmpty ? "∅" : diff.added)
        added.foregroundColor = Theme.ok
        var prefix = AttributedString(diff.prefix)
        prefix.foregroundColor = Theme.ink2
        var suffix = AttributedString(diff.suffix)
        suffix.foregroundColor = Theme.ink2
        var arrow = AttributedString("  →  ")
        arrow.foregroundColor = Theme.ink3
        return Text(prefix + removed + suffix + arrow + prefix + added + suffix)
    }

    // MARK: Grid

    private var grid: some View {
        Grid(alignment: .topLeading, horizontalSpacing: 10, verticalSpacing: 0) {
            GridRow {
                Text("#").font(.system(size: 12, weight: .semibold)).foregroundStyle(Theme.ink3)
                ForEach(Array(view.columns.enumerated()), id: \.offset) { _, name in
                    Text(verbatim: name).font(.system(size: size(12), weight: .semibold)).foregroundStyle(Theme.ink3)
                }
            }
            .padding(.vertical, 6)
            Divider()
            ForEach(Array(view.rows.enumerated()), id: \.offset) { index, row in
                let matches = Highlight.rowMatches(row, quotes: quotes)
                GridRow {
                    Text("\(index + 1)").font(Theme.mono(12)).foregroundStyle(Theme.ink3)
                    ForEach(Array(view.columns.indices), id: \.self) { columnIndex in
                        HighlightedText.make(cell(row, columnIndex), quotes: quotes, activeQuoteIndex: activeQuoteIndex)
                            .font(.system(size: size(13))).foregroundStyle(Theme.ink)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
                .padding(.vertical, 6)
                .padding(.leading, 6)
                .background(matches.isEmpty ? Color.clear : Theme.roseRow)
                .overlay(alignment: .leading) { accent(matches) }
                .id(anchor(matches, fallback: "row-\(index)"))
                Divider()
            }
        }
    }

    // MARK: Records

    private var records: some View {
        VStack(alignment: .leading, spacing: 8) {
            ForEach(Array(view.rows.enumerated()), id: \.offset) { index, row in
                let matches = Highlight.rowMatches(row, quotes: quotes)
                VStack(alignment: .leading, spacing: 3) {
                    Text("Row \(index + 1)").font(.system(size: 12, weight: .semibold)).foregroundStyle(Theme.ink3)
                    ForEach(Array(view.columns.enumerated()), id: \.offset) { columnIndex, name in
                        let value = cell(row, columnIndex)
                        if !value.isEmpty {
                            HStack(alignment: .firstTextBaseline, spacing: 10) {
                                Text(verbatim: name).font(.system(size: size(12))).foregroundStyle(Theme.ink3)
                                    .frame(width: 110 * zoom, alignment: .leading)
                                HighlightedText.make(value, quotes: quotes, activeQuoteIndex: activeQuoteIndex)
                                    .font(.system(size: size(13))).foregroundStyle(Theme.ink)
                                    .frame(maxWidth: .infinity, alignment: .leading)
                            }
                        }
                    }
                }
                .padding(10)
                .background(matches.isEmpty ? Theme.surfaceSubtle : Theme.roseRow, in: RoundedRectangle(cornerRadius: 6))
                .overlay(alignment: .leading) { accent(matches) }
                .id(anchor(matches, fallback: "row-\(index)"))
            }
        }
    }
}
