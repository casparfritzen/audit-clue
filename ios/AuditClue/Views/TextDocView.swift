// TextDocView.swift
// HTML-derived text view (`kind: "text"`), ported from
// `frontend/src/components/docview/TextDocView.tsx`. The server already stripped markup and sent
// plain blocks; this view renders them either as a correspondence thread (initials, named-actor
// pill, timestamps, paragraphs) or as prose paragraphs and key-value / multi-column rows.
// Quote matches get a rose background and an anchor id for scroll-to-quote.

import SwiftUI

/// Renders text blocks as a mail thread or as document prose and rows.
struct TextDocView: View {
    @Environment(WorkbenchStore.self) private var store
    let blocks: [TextBlock]
    let lead: LeadDetail
    let quotes: [IndexedQuote]
    let activeQuoteIndex: Int?
    let zoom: Double

    var body: some View {
        if let thread = DocHelpers.parseMailThread(blocks) {
            mailThread(thread)
        } else if blocks.isEmpty {
            Text("The server extracted 0 text blocks from this file.")
                .font(.system(size: 14)).foregroundStyle(Theme.ink3)
        } else {
            prose
        }
    }

    private func size(_ base: CGFloat) -> CGFloat { base * zoom }

    private func anchor(_ matches: [Int]) -> String? {
        matches.first.map { "quote-\($0)" }
    }

    // MARK: Mail thread

    private func mailThread(_ thread: MailThread) -> some View {
        let actorName = lead.namedActor?.name ?? ""
        return VStack(alignment: .leading, spacing: 14) {
            VStack(alignment: .leading, spacing: 3) {
                HighlightedText.make(thread.subject, quotes: quotes, activeQuoteIndex: activeQuoteIndex)
                    .font(.system(size: size(17), weight: .semibold)).foregroundStyle(Theme.ink)
                Text(thread.metaLine).font(.system(size: size(13))).foregroundStyle(Theme.ink3)
            }
            ForEach(Array(thread.messages.enumerated()), id: \.offset) { index, message in
                let matches = Highlight.rowMatches([message.fromRaw, message.subjectRaw] + message.paragraphs, quotes: quotes)
                let isActor = !actorName.isEmpty && message.fromName == actorName
                HStack(alignment: .top, spacing: 10) {
                    Text(DocHelpers.initials(message.fromName))
                        .font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(isActor ? Theme.roseInk : Theme.ink2)
                        .frame(width: 30, height: 30)
                        .background(isActor ? Theme.roseRow : Theme.line, in: Circle())
                        .accessibilityHidden(true)
                    VStack(alignment: .leading, spacing: 4) {
                        HStack(alignment: .firstTextBaseline, spacing: 6) {
                            HighlightedText.make(message.fromName, quotes: quotes, activeQuoteIndex: activeQuoteIndex)
                                .font(.system(size: size(14), weight: .semibold)).foregroundStyle(Theme.ink)
                            if isActor {
                                Text(store.dataset == .final ? "Named actor" : "Proven actor")
                                    .font(.system(size: 12, weight: .medium)).foregroundStyle(Theme.roseInk)
                                    .padding(.horizontal, 5).padding(.vertical, 1)
                                    .background(Theme.roseRow, in: RoundedRectangle(cornerRadius: 4))
                            }
                            Spacer(minLength: 4)
                            if !message.sentLabel.isEmpty {
                                Text(message.sentLabel).font(.system(size: size(12))).foregroundStyle(Theme.ink3)
                            }
                        }
                        if !message.toName.isEmpty {
                            Text("\(index == 0 ? "to" : "replied to") \(message.toName)")
                                .font(.system(size: size(12))).foregroundStyle(Theme.ink3)
                        }
                        if message.hasOwnSubject {
                            HighlightedText.make(message.subjectRaw, quotes: quotes, activeQuoteIndex: activeQuoteIndex)
                                .font(.system(size: size(13), weight: .medium)).foregroundStyle(Theme.ink2)
                        }
                        ForEach(Array(message.paragraphs.enumerated()), id: \.offset) { pIndex, paragraph in
                            let pMatches = Highlight.rowMatches([paragraph], quotes: quotes)
                            let signature = pIndex == message.paragraphs.count - 1 && paragraph.count < 40
                                && paragraph.range(of: "^(thanks|regards|best|cheers|thank you)",
                                                   options: [.regularExpression, .caseInsensitive]) != nil
                            HighlightedText.make(paragraph, quotes: quotes, activeQuoteIndex: activeQuoteIndex)
                                .font(.system(size: size(14)))
                                .foregroundStyle(signature ? Theme.ink3 : Theme.inkBody)
                                .fixedSize(horizontal: false, vertical: true)
                                .id(anchor(pMatches) ?? "p-\(index)-\(pIndex)")
                        }
                    }
                }
                .id(anchor(matches) ?? "m-\(index)")
            }
        }
    }

    // MARK: Prose

    private enum Group {
        case paragraph(String)
        case rows([[String]])
    }

    private var groups: [Group] {
        var result: [Group] = []
        for block in blocks {
            switch block {
            case .paragraph(let text):
                result.append(.paragraph(text))
            case .row(let cells):
                if case .rows(var rows) = result.last {
                    rows.append(cells)
                    result[result.count - 1] = .rows(rows)
                } else {
                    result.append(.rows([cells]))
                }
            }
        }
        // The first short paragraph is the exhibit heading, shown by the viewer.
        if case .paragraph(let text) = result.first, text.count < 90 { result.removeFirst() }
        return result
    }

    private var prose: some View {
        VStack(alignment: .leading, spacing: 10) {
            ForEach(Array(groups.enumerated()), id: \.offset) { gIndex, group in
                switch group {
                case .paragraph(let text):
                    HighlightedText.make(text, quotes: quotes, activeQuoteIndex: activeQuoteIndex)
                        .font(.system(size: size(14))).foregroundStyle(Theme.inkBody)
                        .fixedSize(horizontal: false, vertical: true)
                        .id(anchor(Highlight.rowMatches([text], quotes: quotes)) ?? "g-\(gIndex)")
                case .rows(let rows):
                    VStack(alignment: .leading, spacing: 0) {
                        ForEach(Array(rows.enumerated()), id: \.offset) { rIndex, cells in
                            row(cells).id(anchor(Highlight.rowMatches(cells, quotes: quotes)) ?? "r-\(gIndex)-\(rIndex)")
                        }
                    }
                }
            }
        }
    }

    private func row(_ cells: [String]) -> some View {
        let matches = Highlight.rowMatches(cells, quotes: quotes)
        let active = activeQuoteIndex.map(matches.contains) ?? false
        return Group2 {
            if cells.count == 2 {
                HStack(alignment: .firstTextBaseline, spacing: 10) {
                    Text(verbatim: cells[0]).font(.system(size: size(13))).foregroundStyle(Theme.ink3)
                        .frame(width: 120 * zoom, alignment: .leading)
                    HighlightedText.make(cells[1], quotes: quotes, activeQuoteIndex: activeQuoteIndex)
                        .font(.system(size: size(13))).foregroundStyle(Theme.ink)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
            } else {
                HStack(alignment: .firstTextBaseline, spacing: 10) {
                    ForEach(Array(cells.enumerated()), id: \.offset) { _, cell in
                        HighlightedText.make(cell, quotes: quotes, activeQuoteIndex: activeQuoteIndex)
                            .font(.system(size: size(13))).foregroundStyle(Theme.ink)
                            .frame(maxWidth: .infinity, alignment: .leading)
                    }
                }
            }
        }
        .padding(.horizontal, 8)
        .padding(.vertical, 5)
        .background(matches.isEmpty ? Color.clear : Theme.roseRow)
        .overlay(alignment: .leading) {
            if !matches.isEmpty { Rectangle().fill(Theme.roseInk).frame(width: active ? 4 : 3) }
        }
    }
}

/// Transparent container so a row can switch layouts under one modifier chain.
private struct Group2<Content: View>: View {
    @ViewBuilder var content: () -> Content
    var body: some View { content() }
}
