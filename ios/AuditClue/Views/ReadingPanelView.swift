// ReadingPanelView.swift
// Checks and reading panel, ported from `frontend/src/components/ReadingPanel.tsx`: model,
// prompt version and cached badge; held exhibits; the check-count filter; the red "Do not
// accuse" banner for failed blocking checks; the nine deterministic checks in three groups with
// expandable details and exhibit links; the collapsible quotes group; and honest empty, loading
// and 503 states. Nothing is guessed when the reading is unavailable.

import SwiftUI

/// Reading panel for one scheme.
struct ReadingPanelView: View {
    @Environment(WorkbenchStore.self) private var store
    @Environment(WorkbenchUIState.self) private var ui
    let lead: LeadDetail
    @State private var filter: CheckStatus?
    @State private var closedGroups: Set<String> = ["quotes"]
    @State private var openChecks: Set<String> = []

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            if !lead.documents.isEmpty { exhibits }
            if let reading = lead.reading {
                readingBody(reading)
            } else {
                emptyState
            }
        }
        .padding(16)
        .onChange(of: lead.leadId) { filter = nil }
    }

    // MARK: Exhibits

    private var exhibits: some View {
        let selected = ui.documentId(for: lead, dataset: store.dataset)
        return VStack(alignment: .leading, spacing: 6) {
            SectionCaption(text: "Held exhibits")
            ForEach(Array(lead.documents.enumerated()), id: \.element.documentId) { index, doc in
                Button {
                    ui.openDocument(doc.documentId, lead: lead, dataset: store.dataset)
                } label: {
                    HStack(spacing: 8) {
                        Text(DocHelpers.exhibitLetter(index))
                            .font(.system(size: 12, weight: .bold))
                            .foregroundStyle(Theme.roseInk)
                            .frame(width: 22, height: 22)
                            .background(Theme.roseRow, in: RoundedRectangle(cornerRadius: 4))
                        VStack(alignment: .leading, spacing: 1) {
                            Text(DocHelpers.displayName(doc.filename)).font(.system(size: 14, weight: .medium))
                                .foregroundStyle(Theme.ink)
                            Text("\(Format.contentTypeLabel(doc.contentType)) · \(doc.entryNumber)")
                                .font(Theme.mono(12)).foregroundStyle(Theme.ink3)
                        }
                        Spacer()
                        Image(systemName: "chevron.right").font(.system(size: 12)).foregroundStyle(Theme.ink3)
                    }
                    .padding(.horizontal, 10)
                    .frame(minHeight: 44)
                    .background(doc.documentId == selected ? Theme.selected : Theme.surfaceSubtle,
                                in: RoundedRectangle(cornerRadius: 8))
                }
                .buttonStyle(.plain)
                .accessibilityLabel("Exhibit \(DocHelpers.exhibitLetter(index)), \(doc.filename)")
            }
        }
    }

    // MARK: Reading

    @ViewBuilder
    private func readingBody(_ reading: Reading) -> some View {
        let ordered = DraftRules.orderedChecks(reading)
        let byCode = Dictionary(ordered.map { ($0.check.code, $0) }, uniquingKeysWith: { first, _ in first })
        let blocking = ordered.filter { $0.check.status == .fail && Config.blockingChecks.contains($0.check.code) }
        let quotes = Highlight.indexQuotes(reading)

        HStack(alignment: .firstTextBaseline) {
            Text("Read \(Format.clock(reading.readAt))\(reading.cached ? " · cached" : "")")
                .font(.system(size: 13)).foregroundStyle(Theme.ink2)
            Spacer()
            Text("\(reading.model) · \(reading.promptVersion)")
                .font(Theme.mono(12)).foregroundStyle(Theme.ink3).lineLimit(1)
        }
        if store.readingUI == .loading {
            Label("Re-reading \(Format.plural(lead.documents.count, "document"))… 0 PBC units.", systemImage: "hourglass")
                .font(.system(size: 13)).foregroundStyle(Theme.ink2)
        } else if case .unavailable(let message) = store.readingUI {
            Banner(tone: .warn, title: "Re-read unavailable", detail: "\(message). The reading below is the last one the server returned.")
        } else if case .failed(let message) = store.readingUI {
            Banner(tone: .bad, title: "Re-read failed", detail: message)
        }

        filterBar(ordered)

        if !blocking.isEmpty {
            Banner(tone: .bad,
                   title: blocking.count == 1
                       ? "Do not accuse — \(Config.checkLabel(blocking[0].check.code).lowercased()) failed"
                       : "Do not accuse — \(blocking.count) checks failed",
                   detail: blocking.map(\.check.detail).joined(separator: "\n"))
        }

        ForEach(Config.checkGroups) { group in
            let items = group.codes.compactMap { byCode[$0] }
            let visible = filter.map { status in items.filter { $0.check.status == status } } ?? items
            if !visible.isEmpty {
                checkGroup(id: group.id, label: group.label, items: items, visible: visible, quotes: quotes)
            }
        }
        let extra = ordered.filter { !Config.checkOrder.contains($0.check.code) }
        if !extra.isEmpty {
            checkGroup(id: "other", label: "Other server checks", items: extra,
                       visible: filter.map { status in extra.filter { $0.check.status == status } } ?? extra,
                       quotes: quotes)
        }
        if let filter, !ordered.contains(where: { $0.check.status == filter }) {
            Text("No checks with status “\(Semantics.check(filter).label.lowercased())”.")
                .font(.system(size: 14)).foregroundStyle(Theme.ink3)
        }

        if filter == nil, !quotes.isEmpty { quotesGroup(quotes) }
    }

    private func filterBar(_ ordered: [OrderedCheck]) -> some View {
        let counts = Dictionary(grouping: ordered, by: \.check.status).mapValues(\.count)
        let statuses: [CheckStatus] = (counts[.unknown] ?? 0) > 0 ? [.pass, .warn, .fail, .unknown] : [.pass, .warn, .fail]
        return HStack(spacing: 6) {
            ForEach(statuses, id: \.self) { status in
                let semantic = Semantics.check(status)
                let active = filter == status
                Button {
                    filter = active ? nil : status
                } label: {
                    HStack(spacing: 5) {
                        Image(systemName: semantic.symbol).font(.system(size: 12, weight: .bold))
                            .foregroundStyle(Theme.color(semantic.tone))
                        Text("\(counts[status] ?? 0)").font(Theme.mono(14, weight: .semibold)).foregroundStyle(Theme.ink)
                    }
                    .padding(.horizontal, 12)
                    .frame(minHeight: 36)
                    .background(active ? Theme.selected : Theme.paper, in: RoundedRectangle(cornerRadius: 7))
                    .overlay(RoundedRectangle(cornerRadius: 7).stroke(active ? Theme.ink3 : Theme.cardBorder))
                }
                .buttonStyle(.plain)
                .accessibilityLabel("\(counts[status] ?? 0) \(semantic.label.lowercased())")
                .accessibilityAddTraits(active ? .isSelected : [])
            }
            if filter != nil {
                Button("Clear") { filter = nil }.font(.system(size: 14)).foregroundStyle(Theme.ink2)
            }
            Spacer()
        }
    }

    private func checkGroup(id: String, label: String, items: [OrderedCheck], visible: [OrderedCheck],
                            quotes: [IndexedQuote]) -> some View {
        let closed = closedGroups.contains(id)
        return VStack(alignment: .leading, spacing: 0) {
            Button {
                if closed { closedGroups.remove(id) } else { closedGroups.insert(id) }
            } label: {
                HStack(spacing: 8) {
                    Image(systemName: closed ? "chevron.right" : "chevron.down").font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(Theme.ink3).frame(width: 14)
                    Text(label).font(.system(size: 15, weight: .semibold)).foregroundStyle(Theme.ink)
                    Spacer()
                    HStack(spacing: 2) {
                        ForEach(items) { item in
                            RoundedRectangle(cornerRadius: 1.5)
                                .fill(Theme.color(Semantics.check(item.check.status).tone))
                                .frame(width: 14, height: 5)
                        }
                    }
                    .accessibilityHidden(true)
                    Text(DraftRules.groupSummary(items)).font(.system(size: 13)).foregroundStyle(Theme.ink2)
                }
                .frame(minHeight: 44)
            }
            .buttonStyle(.plain)
            if !closed {
                ForEach(visible) { item in
                    checkRow(item, quotes: quotes)
                    Divider()
                }
            }
        }
    }

    private func checkRow(_ item: OrderedCheck, quotes: [IndexedQuote]) -> some View {
        let check = item.check
        let semantic = Semantics.check(check.status)
        let key = "\(lead.leadId):\(check.code)"
        let open = openChecks.contains(key)
        let docIndex = check.source.flatMap { source in lead.documents.firstIndex { $0.filename == source } }
        let doc = docIndex.map { lead.documents[$0] }
        let matched = doc.flatMap { doc in
            quotes.first { $0.quote.documentId == doc.documentId && $0.quote.verified != .notFound }
        }
        return VStack(alignment: .leading, spacing: 6) {
            Button {
                if open { openChecks.remove(key) } else { openChecks.insert(key) }
            } label: {
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    Rectangle().fill(Theme.color(semantic.tone)).frame(width: 3, height: 16)
                        .accessibilityHidden(true)
                    Text(Config.checkLabel(check.code)).font(.system(size: 14)).foregroundStyle(Theme.ink)
                        .multilineTextAlignment(.leading)
                    Spacer(minLength: 6)
                    StatusBadge(semantic: semantic)
                }
                .frame(minHeight: 40)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityHint(open ? "Hides the detail" : "Shows the detail")

            HStack(spacing: 6) {
                if let doc, let docIndex {
                    Button("Exhibit \(DocHelpers.exhibitLetter(docIndex))") {
                        ui.openDocument(doc.documentId, lead: lead, dataset: store.dataset)
                    }
                    .font(.system(size: 13, weight: .medium))
                    .foregroundStyle(Theme.roseInk)
                } else {
                    Text(DocHelpers.shortSource(check.source)).font(.system(size: 12)).foregroundStyle(Theme.ink3)
                }
                Spacer()
            }
            .padding(.leading, 11)

            if open {
                Text(check.detail).font(.system(size: 13)).foregroundStyle(Theme.inkBody)
                    .fixedSize(horizontal: false, vertical: true)
                    .padding(.leading, 11)
                if let source = check.source {
                    Text(source).font(Theme.mono(12)).foregroundStyle(Theme.ink3).padding(.leading, 11)
                        .textSelection(.enabled)
                }
                if let matched, let docIndex {
                    Button {
                        ui.focusQuote(matched, lead: lead, dataset: store.dataset)
                    } label: {
                        VStack(alignment: .leading, spacing: 3) {
                            Text("“\(matched.quote.text)”").font(.system(size: 13)).foregroundStyle(Theme.ink)
                                .multilineTextAlignment(.leading)
                            Text("Exhibit \(DocHelpers.exhibitLetter(docIndex)) →").font(.system(size: 12, weight: .medium))
                                .foregroundStyle(Theme.roseInk)
                        }
                        .padding(10)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .background(Theme.roseRow, in: RoundedRectangle(cornerRadius: 6))
                    }
                    .buttonStyle(.plain)
                    .padding(.leading, 11)
                }
            }
        }
        .padding(.vertical, 4)
    }

    private func quotesGroup(_ quotes: [IndexedQuote]) -> some View {
        let closed = closedGroups.contains("quotes")
        let notFound = quotes.filter { $0.quote.verified == .notFound }.count
        return VStack(alignment: .leading, spacing: 0) {
            Button {
                if closed { closedGroups.remove("quotes") } else { closedGroups.insert("quotes") }
            } label: {
                HStack(spacing: 8) {
                    Image(systemName: closed ? "chevron.right" : "chevron.down").font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(Theme.ink3).frame(width: 14)
                    Text("Quotes").font(.system(size: 15, weight: .semibold)).foregroundStyle(Theme.ink)
                    Spacer()
                    Text(notFound > 0 ? "\(notFound) not found" : "\(quotes.count) located")
                        .font(.system(size: 13)).foregroundStyle(notFound > 0 ? Theme.bad : Theme.ink2)
                }
                .frame(minHeight: 44)
            }
            .buttonStyle(.plain)
            if !closed {
                ForEach(quotes) { quote in
                    quoteRow(quote)
                    Divider()
                }
            }
        }
    }

    private func quoteRow(_ quote: IndexedQuote) -> some View {
        let verified = Semantics.quoteVerified(quote.quote.verified)
        let docIndex = lead.documents.firstIndex { $0.documentId == quote.quote.documentId }
        let docLabel = docIndex.map { "\(DocHelpers.exhibitLetter($0)) · \(DocHelpers.displayName(lead.documents[$0].filename))" }
            ?? quote.quote.documentId
        let active = ui.activeQuote?.index == quote.index
        return Button {
            ui.focusQuote(quote, lead: lead, dataset: store.dataset)
        } label: {
            VStack(alignment: .leading, spacing: 6) {
                Text("“\(quote.quote.text)”").font(.system(size: 14)).foregroundStyle(Theme.ink)
                    .multilineTextAlignment(.leading)
                HStack(spacing: 6) {
                    StatusBadge(semantic: verified)
                    Text(Semantics.quoteSupports(quote.quote.supports)).font(.system(size: 12)).foregroundStyle(Theme.ink3)
                    Spacer()
                    Text(docLabel).font(.system(size: 12)).foregroundStyle(Theme.ink2).lineLimit(1)
                }
            }
            .padding(.vertical, 8)
            .padding(.horizontal, 6)
            .background(active ? Theme.selected : .clear)
            .overlay(alignment: .leading) {
                Rectangle().fill(Theme.color(verified.tone)).frame(width: 2)
            }
        }
        .buttonStyle(.plain)
    }

    // MARK: Empty states

    @ViewBuilder
    private var emptyState: some View {
        let docCount = lead.documents.count
        if docCount == 0 {
            StateMessage(title: "Nothing to check yet",
                         detail: lead.state == .lookalike
                             ? "A dated disclosure clears this scheme."
                             : "The nine checks run on held documents. Pull one entry first.") {
                if lead.state != .lookalike {
                    Button("Go to Entries") { ui.setTab(.entries, lead: lead, dataset: store.dataset) }
                        .buttonStyle(SecondaryButtonStyle())
                        .padding(.top, 6)
                }
            }
        } else {
            switch store.readingUI {
            case .loading:
                StateMessage(title: "Reading \(Format.plural(docCount, "document"))…",
                             detail: "No PBC units are used for reading.", busy: true)
            case .unavailable(let message), .failed(let message):
                StateMessage(title: "Reading unavailable",
                             detail: "\(message). Nothing is guessed in its place. The held documents stay readable.") {
                    Button("Retry reading · 0 units") { store.runReading(force: false) }
                        .buttonStyle(SecondaryButtonStyle())
                        .padding(.top, 6)
                }
            case .idle:
                StateMessage(title: "Not read yet",
                             detail: "\(docCount == 1 ? "1 document is" : "\(docCount) documents are") ready.") {
                    Button("Run reading · 0 units") { store.runReading(force: false) }
                        .buttonStyle(SecondaryButtonStyle())
                        .padding(.top, 6)
                }
            }
        }
    }
}
