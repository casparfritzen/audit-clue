// EntryDrilldownView.swift
// Inline single-entry drill-down, ported from `frontend/src/components/EntryDrilldown.tsx`:
// all journal lines of one Entry number from ClickHouse
// (`GET /api/datasets/{ds}/entries/{entry_number}`). Values shared by every line form a compact
// metadata strip; varying columns form a native grid. Explicit loading, empty and error states.

import SwiftUI

/// Journal lines of one Entry.
struct EntryDrilldownView: View {
    @Environment(WorkbenchStore.self) private var store
    let entryNumber: String
    @State private var state: Loadable<EntryLookupResponse> = .idle
    @State private var attempt = 0

    var body: some View {
        HStack(alignment: .top, spacing: 10) {
            Rectangle().fill(Theme.line).frame(width: 2).accessibilityHidden(true)
            content.frame(maxWidth: .infinity, alignment: .leading)
        }
        .task(id: "\(store.dataset.rawValue):\(entryNumber):\(attempt)") { await load() }
    }

    @ViewBuilder
    private var content: some View {
        if let message = state.errorMessage, state.value == nil {
            VStack(alignment: .leading, spacing: 6) {
                Text("Ledger lines for \(entryNumber) unavailable — \(message)")
                    .font(Theme.ui(13)).foregroundStyle(Theme.bad)
                Button("Retry lookup") { attempt += 1 }
                    .font(Theme.ui(13, weight: .medium))
            }
        } else if let data = state.value {
            if data.rows.isEmpty {
                Text("ClickHouse returned 0 lines for \(entryNumber).").font(Theme.ui(13)).foregroundStyle(Theme.ink3)
            } else {
                lines(data)
            }
        } else {
            HStack(spacing: 6) {
                ProgressView().controlSize(.small)
                Text("Reading \(entryNumber) from ClickHouse…").font(Theme.ui(13)).foregroundStyle(Theme.ink3)
            }
        }
    }

    private func load() async {
        let dataset = store.dataset
        let origin = store.backendURL
        let key = "\(dataset.rawValue):\(entryNumber)"
        if let cached = store.entryCache[key] {
            state = .loaded(cached)
            return
        }
        state = .loading(previous: nil)
        do {
            let response = try await store.client.entry(dataset, entryNumber: entryNumber)
            guard !Task.isCancelled, store.dataset == dataset, store.backendURL == origin else { return }
            store.entryCache[key] = response
            state = .result(response, isEmpty: response.rows.isEmpty)
        } catch {
            guard !Task.isCancelled else { return }
            state = .failure(error, previous: nil)
        }
    }

    private func lines(_ data: EntryLookupResponse) -> some View {
        let (shared, varying) = split(data)
        return VStack(alignment: .leading, spacing: 8) {
            Text("\(Format.plural(data.rows.count, "line")) · ClickHouse")
                .font(Theme.ui(12, weight: .semibold)).foregroundStyle(Theme.ink2)
            FlowText(pairs: shared.filter { !$0.1.isEmpty })
            if !varying.isEmpty {
                ScrollView(.horizontal) {
                    Grid(alignment: .leading, horizontalSpacing: 14, verticalSpacing: 6) {
                        GridRow {
                            ForEach(varying, id: \.self) { column in
                                Text(column).font(Theme.ui(12, weight: .semibold)).foregroundStyle(Theme.ink3)
                                    .gridColumnAlignment(Self.isAmount(column) ? .trailing : .leading)
                            }
                        }
                        Divider()
                        ForEach(Array(data.rows.enumerated()), id: \.offset) { _, row in
                            GridRow {
                                ForEach(varying, id: \.self) { column in
                                    let value = Self.format(column, row[column]?.displayText ?? "")
                                    Text(value)
                                        .font(Self.isAmount(column) || Self.isID(column) ? Theme.mono(12) : .system(size: 13))
                                        .foregroundStyle(Theme.ink)
                                        .fixedSize()
                                }
                            }
                        }
                    }
                    .padding(.vertical, 4)
                }
            }
        }
    }

    private func split(_ data: EntryLookupResponse) -> ([(String, String)], [String]) {
        var shared: [(String, String)] = []
        var varying: [String] = []
        for column in data.columns {
            let values = data.rows.map { $0[column]?.displayText ?? "" }
            let first = values.first ?? ""
            if data.rows.count <= 1 || values.allSatisfy({ $0 == first }) {
                shared.append((column, first))
            } else {
                varying.append(column)
            }
        }
        return (shared, varying)
    }

    private static func isAmount(_ column: String) -> Bool {
        column.range(of: #"\b(debit|credit|amount|dr|cr)\b"#, options: [.regularExpression, .caseInsensitive]) != nil
    }

    private static func isID(_ column: String) -> Bool {
        column.range(of: #"\bid\b"#, options: [.regularExpression, .caseInsensitive]) != nil
    }

    private static func format(_ column: String, _ raw: String) -> String {
        guard isAmount(column) else { return raw }
        let trimmed = raw.trimmingCharacters(in: .whitespaces)
        if ["0", "0.0", "0.00"].contains(trimmed) { return "" }
        if let value = Double(trimmed.replacingOccurrences(of: ",", with: "")) { return Format.usd(value) }
        return raw
    }
}

/// Wrapping `column: value` pairs.
private struct FlowText: View {
    let pairs: [(String, String)]

    var body: some View {
        var text = Text("")
        for (index, pair) in pairs.enumerated() {
            if index > 0 { text = text + Text("   ") }
            text = text + Text("\(pair.0): ").foregroundStyle(Theme.ink3) + Text(pair.1).foregroundStyle(Theme.ink)
        }
        return text.font(Theme.ui(13)).fixedSize(horizontal: false, vertical: true)
    }
}
