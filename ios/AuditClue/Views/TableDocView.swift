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
                            Text(verbatim: pair.key).font(Theme.ui(size(13))).foregroundStyle(Theme.ink3)
                                .frame(width: 120 * zoom, alignment: .leading)
                            Text(verbatim: pair.value).font(Theme.ui(size(13))).foregroundStyle(Theme.ink)
                        }
                    }
                }
            }
            if view.truncated {
                Banner(tone: .warn, title: "Rows truncated",
                       detail: "The server capped this file at \(view.rows.count) rows. Rows below the cap are not shown.")
            }
            if view.rows.isEmpty {
                Text("The file has a header and 0 rows.").font(Theme.ui(14)).foregroundStyle(Theme.ink3)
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

    /// Uses the first matching quote as the row’s scroll target.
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
                let timestamp = cell(row, at)
                let date = timestamp.split(whereSeparator: { $0 == " " || $0 == "T" }).first.map(String.init) ?? timestamp
                let previousDate = index == 0 ? nil : cell(view.rows[index - 1], at).split(whereSeparator: { $0 == " " || $0 == "T" }).first.map(String.init)
                if previousDate != date {
                    Text(verbatim: date).font(Theme.ui(size(13), weight: .semibold))
                        .foregroundStyle(Theme.ink2).padding(.vertical, 8)
                }
                HStack(alignment: .top, spacing: 7) {
                    Text(verbatim: String(timestamp.dropFirst(date.count).dropFirst().prefix(5)))
                        .font(Theme.mono(size(12))).foregroundStyle(Theme.mute)
                    VStack(spacing: 0) {
                        Circle().fill(isActor ? Theme.roseInk : Theme.paper)
                            .overlay(Circle().strokeBorder(isActor ? Theme.roseInk : Theme.cardBorder))
                            .frame(width: 9, height: 9)
                        Rectangle().fill(Theme.cardBorder).frame(width: 1)
                    }.padding(.top, 4)
                    VStack(alignment: .leading, spacing: 5) {
                        HighlightedText.make(person.name, quotes: quotes, activeQuoteIndex: activeQuoteIndex)
                            .font(Theme.ui(size(14), weight: .semibold))
                        if !person.id.isEmpty { Text(verbatim: "#\(person.id)").font(Theme.mono(size(12))).foregroundStyle(Theme.ink2) }
                        if isActor {
                            Text(store.dataset == .final ? "Named actor" : "Proven actor")
                                .font(Theme.ui(12, weight: .medium)).foregroundStyle(Theme.roseInk)
                                .padding(.horizontal, 7).padding(.vertical, 2).background(Theme.roseRow, in: Capsule())
                        }
                        if entryNumbers.contains(recordText) {
                            Button(recordText) { ui.jumpToEntry(recordText, lead: lead, dataset: store.dataset) }
                                .font(Theme.mono(size(12), weight: .medium)).foregroundStyle(Theme.roseInk).frame(minHeight: 44)
                        } else if !recordText.isEmpty {
                            Text(verbatim: recordText).font(Theme.mono(size(12))).foregroundStyle(Theme.ink2)
                        }
                        VStack(alignment: .leading, spacing: 4) {
                            Text(verbatim: cell(row, field)).font(Theme.ui(size(13))).foregroundStyle(Theme.ink2)
                            diffText(diff).font(Theme.mono(size(13))).fixedSize(horizontal: false, vertical: true)
                        }.padding(8).frame(maxWidth: .infinity, alignment: .leading)
                            .background(matches.isEmpty ? Theme.paper : Theme.roseRow, in: RoundedRectangle(cornerRadius: 8))
                            .overlay(RoundedRectangle(cornerRadius: 8).strokeBorder(matches.isEmpty ? Theme.cardBorder : Theme.roseInk))
                    }
                }
                .padding(.vertical, 5)
                .id(anchor(matches, fallback: "row-\(index)"))
            }
        }
    }

    /// Shows the shared context around a field change and marks the removed and added text.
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
                Text("#").font(Theme.ui(12, weight: .semibold)).foregroundStyle(Theme.ink3)
                ForEach(Array(view.columns.enumerated()), id: \.offset) { _, name in
                    Text(verbatim: name).font(Theme.ui(size(12), weight: .semibold)).foregroundStyle(Theme.ink3)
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
                            .font(Theme.ui(size(13))).foregroundStyle(Theme.ink)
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
                    Text("Row \(index + 1)").font(Theme.ui(12, weight: .semibold)).foregroundStyle(Theme.ink3)
                    ForEach(Array(view.columns.enumerated()), id: \.offset) { columnIndex, name in
                        let value = cell(row, columnIndex)
                        if !value.isEmpty {
                            HStack(alignment: .firstTextBaseline, spacing: 10) {
                                Text(verbatim: name).font(Theme.ui(size(12))).foregroundStyle(Theme.ink3)
                                    .frame(width: 110 * zoom, alignment: .leading)
                                HighlightedText.make(value, quotes: quotes, activeQuoteIndex: activeQuoteIndex)
                                    .font(Theme.ui(size(13))).foregroundStyle(Theme.ink)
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
