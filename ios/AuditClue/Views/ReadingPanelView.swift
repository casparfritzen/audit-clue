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
    @State private var closedGroups: Set<String> = ["quotes"]
    @State private var openChecks: Set<String> = []

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            if let reading = lead.reading {
                readingBody(reading)
            } else {
                emptyState
            }
        }
        .padding(16)
        .onChange(of: lead.leadId) { openChecks = []; closedGroups = ["quotes"] }
    }

    @ViewBuilder
    /// Renders the server reading and the nine ordered checks.
    private func readingBody(_ reading: Reading) -> some View {
        let ordered = DraftRules.orderedChecks(reading)
        let byCode = Dictionary(ordered.map { ($0.check.code, $0) }, uniquingKeysWith: { first, _ in first })
        let blocking = ordered.filter { $0.check.status == .fail && Config.blockingChecks.contains($0.check.code) }
        let quotes = Highlight.indexQuotes(reading)

        if !blocking.isEmpty {
            Banner(tone: .bad, title: "Do not accuse — a blocking check failed",
                   detail: blocking.map(\.check.detail).joined(separator: "\n"))
        }
        if store.readingUI == .loading {
            ProgressView("Reading documents…").font(Theme.ui(13))
        } else if case .unavailable(let message) = store.readingUI {
            Banner(tone: .warn, title: "Reading unavailable", detail: message)
        } else if case .failed(let message) = store.readingUI {
            Banner(tone: .warn, title: "Reading failed", detail: message)
        }
        HStack {
            Text(summary(ordered)).font(Theme.ui(13, weight: .medium))
            Spacer()
            Menu {
                Text("\(reading.model) · \(reading.promptVersion)")
                if !store.accuseLocked {
                    Button("Re-read · 0 units") { store.runReading(force: true) }
                        .disabled(store.readingUI == .loading)
                }
            } label: {
                Text("Read \(Format.clock(reading.readAt))").font(Theme.ui(13)).foregroundStyle(Theme.ink3)
                    .frame(minHeight: 44)
            }
            .accessibilityLabel("Reading details and actions")
        }
        ForEach(Config.checkGroups) { group in
            checkGroup(group.label, items: group.codes.compactMap { byCode[$0] }, quotes: quotes)
        }
        let extra = ordered.filter { !Config.checkOrder.contains($0.check.code) }
        if !extra.isEmpty { checkGroup("Other server checks", items: extra, quotes: quotes) }
        if !quotes.isEmpty { quotesGroup(quotes) }
    }

    /// Summarizes every reported or missing check without interpreting unknown as a pass.
    private func summary(_ ordered: [OrderedCheck]) -> String {
        let counts = Dictionary(grouping: ordered, by: \.check.status).mapValues(\.count)
        return [CheckStatus.pass, .warn, .fail, .unknown].compactMap { status in
            guard let count = counts[status], count > 0 else { return nil }
            return switch status {
            case .pass: "\(count) passed"
            case .warn: Format.plural(count, "warning")
            case .fail: "\(count) failed"
            case .unknown: "\(count) unknown"
            }
        }.joined(separator: " · ")
    }

    /// Collects related checks in a single card.
    private func checkGroup(_ label: String, items: [OrderedCheck], quotes: [IndexedQuote]) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(label).font(Theme.ui(15, weight: .semibold)).foregroundStyle(Theme.ink2)
            VStack(spacing: 0) {
                ForEach(items) { item in
                    checkRow(item.check, quotes: quotes)
                    if item.id != items.last?.id { Divider() }
                }
            }
            .background(Theme.paper, in: RoundedRectangle(cornerRadius: 14))
            .overlay(RoundedRectangle(cornerRadius: 14).strokeBorder(Theme.cardBorder))
        }
    }

    /// Expands one check and links to its source document when held.
    private func checkRow(_ check: ReadingCheck, quotes: [IndexedQuote]) -> some View {
        let semantic = Semantics.check(check.status)
        let open = openChecks.contains(check.code)
        let sourceIndex = check.source.flatMap { source in
            lead.documents.firstIndex { $0.documentId == source || $0.filename == source || source.hasSuffix("/" + $0.filename) }
        }
        return VStack(alignment: .leading, spacing: 0) {
            Button {
                if open { openChecks.remove(check.code) } else { openChecks.insert(check.code) }
            } label: {
                HStack(spacing: 8) {
                    Image(systemName: semantic.symbol).font(.footnote.weight(.semibold))
                        .foregroundStyle(Theme.color(semantic.tone)).frame(width: 26, height: 26)
                        .background(Theme.background(semantic.tone), in: Circle()).accessibilityHidden(true)
                    Text(Config.checkLabel(check.code)).font(Theme.ui(15)).frame(maxWidth: .infinity, alignment: .leading)
                    Text(semantic.label).font(Theme.ui(12)).foregroundStyle(Theme.color(semantic.tone))
                    Image(systemName: open ? "chevron.up" : "chevron.down").font(.caption2).foregroundStyle(Theme.mute)
                }
                .frame(minHeight: 48).contentShape(Rectangle())
            }.buttonStyle(.plain).accessibilityValue(open ? "Expanded" : "Collapsed")
            if open {
                Text(check.detail).font(Theme.ui(15)).foregroundStyle(Theme.inkBody)
                if let index = sourceIndex {
                    let doc = lead.documents[index]
                    Button {
                        if let quote = quotes.first(where: { $0.quote.documentId == doc.documentId && DraftRules.isLocated($0.quote) }) {
                            ui.focusQuote(quote, lead: lead, dataset: store.dataset)
                        } else { ui.openDocument(doc.documentId, lead: lead, dataset: store.dataset) }
                    } label: {
                        Label("Open Exhibit \(DocHelpers.exhibitLetter(index))", systemImage: "arrow.right")
                            .font(Theme.ui(15, weight: .medium)).foregroundStyle(Theme.roseInk).frame(minHeight: 44)
                    }.buttonStyle(.plain)
                } else if let source = check.source {
                    Text("Source: \(source)").font(Theme.ui(13)).foregroundStyle(Theme.mute).textSelection(.enabled)
                        .padding(.vertical, 8)
                }
            }
        }.padding(.horizontal, 10).padding(.bottom, open ? 6 : 0)
    }

    /// Summarizes the reading’s quotes and expands their verification details on demand.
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
                    Text("Quotes").font(Theme.ui(15, weight: .semibold)).foregroundStyle(Theme.ink)
                    Spacer()
                    Text(notFound > 0 ? "\(notFound) not found" : "\(quotes.count) located")
                        .font(Theme.ui(13)).foregroundStyle(notFound > 0 ? Theme.bad : Theme.ink2)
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

    /// Displays the reported quote and links to its source when the exhibit is held.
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
                Text("“\(quote.quote.text)”").font(Theme.ui(14)).foregroundStyle(Theme.ink)
                    .multilineTextAlignment(.leading)
                HStack(spacing: 6) {
                    StatusBadge(semantic: verified)
                    Text(Semantics.quoteSupports(quote.quote.supports)).font(Theme.ui(12)).foregroundStyle(Theme.ink3)
                    Spacer()
                    Text(docLabel).font(Theme.ui(12)).foregroundStyle(Theme.ink2).lineLimit(1)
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
        .disabled(docIndex == nil)
    }

    // MARK: Empty states

    @ViewBuilder
    private var emptyState: some View {
        let docCount = lead.documents.count
        if docCount == 0 {
            StateMessage(title: "Nothing to check yet",
                         detail: store.pbcLocked ? "Final is read-only. No checks were returned for this scheme." : lead.state == .lookalike
                             ? lead.clearedReason ?? "The records cleared this look-alike."
                             : "The nine checks run on held documents. Pull one entry first.") {
                if lead.state != .lookalike {
                    Button("Go to entries") { ui.setTab(.entries, lead: lead, dataset: store.dataset) }
                        .buttonStyle(SecondaryButtonStyle())
                        .padding(.top, 6)
                }
            }
        } else if store.accuseLocked {
            StateMessage(title: "No reading on file", detail: "The Final case is read-only. Its held exhibits are available to review.")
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
