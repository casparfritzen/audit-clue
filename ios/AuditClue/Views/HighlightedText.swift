// HighlightedText.swift
// Plain text with exact-substring highlights for verified quotes, ported from
// `frontend/src/components/docview/HighlightedText.tsx`. The text is a SwiftUI `Text` built
// from an `AttributedString` of plain characters, so no markup from a document is interpreted.

import SwiftUI

/// Builds highlighted plain text.
enum HighlightedText {
    /// Returns `text` as a `Text` with quote runs on a rose background (stronger when active).
    static func make(_ text: String, quotes: [IndexedQuote], activeQuoteIndex: Int?) -> Text {
        guard !quotes.isEmpty else { return Text(verbatim: text) }
        var attributed = AttributedString()
        for segment in Highlight.split(text, quotes: quotes) {
            var run = AttributedString(segment.text)
            if let index = segment.quoteIndex {
                run.backgroundColor = index == activeQuoteIndex ? Theme.roseActive : Theme.roseBg
                if index == activeQuoteIndex { run.underlineStyle = .single }
            }
            attributed.append(run)
        }
        return Text(attributed)
    }
}
