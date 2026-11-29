// Highlight.swift
// Quote location helpers for the safe document viewer, ported from
// `frontend/src/utils/highlight.ts`. Quotes match as exact substrings of plain text. The viewer
// never guesses a position: when a quote is not located, the view says so in words.

import Foundation

/// A reading quote plus its position in `reading.quotes`, used as a stable anchor.
nonisolated struct IndexedQuote: Sendable, Hashable, Identifiable {
    let quote: ReadingQuote
    let index: Int
    var id: Int { index }
}

/// One run of text, plain or covered by one quote.
nonisolated struct TextSegment: Sendable, Hashable {
    let text: String
    let quoteIndex: Int?
}

/// Pure quote-matching functions.
nonisolated enum Highlight {
    /// Adds the array index to every quote of a reading.
    static func indexQuotes(_ reading: Reading?) -> [IndexedQuote] {
        guard let reading else { return [] }
        return reading.quotes.enumerated().map { IndexedQuote(quote: $0.element, index: $0.offset) }
    }

    /// Quotes that cite one document and that the server did not mark `not_found`.
    static func locatable(_ quotes: [IndexedQuote], documentId: String) -> [IndexedQuote] {
        quotes.filter {
            $0.quote.documentId == documentId && $0.quote.verified != .notFound
                && !$0.quote.text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        }
    }

    /// Splits text into plain and quoted segments by exact substring match.
    /// When ranges overlap, the earlier start wins, then the longer quote.
    static func split(_ text: String, quotes: [IndexedQuote]) -> [TextSegment] {
        var ranges: [(range: Range<String.Index>, quoteIndex: Int)] = []
        for item in quotes where !item.quote.text.isEmpty {
            var searchStart = text.startIndex
            while searchStart < text.endIndex,
                  let found = text.range(of: item.quote.text, range: searchStart..<text.endIndex) {
                ranges.append((found, item.index))
                searchStart = found.upperBound
            }
        }
        guard !ranges.isEmpty else { return [TextSegment(text: text, quoteIndex: nil)] }
        ranges.sort { lhs, rhs in
            lhs.range.lowerBound != rhs.range.lowerBound
                ? lhs.range.lowerBound < rhs.range.lowerBound
                : lhs.range.upperBound > rhs.range.upperBound
        }
        var segments: [TextSegment] = []
        var cursor = text.startIndex
        for item in ranges where item.range.lowerBound >= cursor {
            if item.range.lowerBound > cursor {
                segments.append(TextSegment(text: String(text[cursor..<item.range.lowerBound]), quoteIndex: nil))
            }
            segments.append(TextSegment(text: String(text[item.range]), quoteIndex: item.quoteIndex))
            cursor = item.range.upperBound
        }
        if cursor < text.endIndex {
            segments.append(TextSegment(text: String(text[cursor...]), quoteIndex: nil))
        }
        return segments
    }

    private static func collapse(_ value: String) -> String {
        value.split(whereSeparator: \.isWhitespace).joined(separator: " ")
    }

    /// Indexes of quotes found in one table row: one cell contains it, or the cells joined by a
    /// common CSV separator contain it. Whitespace runs collapse before comparison.
    static func rowMatches(_ cells: [String], quotes: [IndexedQuote]) -> [Int] {
        guard !quotes.isEmpty else { return [] }
        let normalized = cells.map(collapse)
        let joined = [",", ", ", " ", " | "].map { normalized.joined(separator: $0) }
        return quotes.compactMap { item in
            let needle = collapse(item.quote.text)
            guard !needle.isEmpty else { return nil }
            let hit = normalized.contains { $0.contains(needle) } || joined.contains { $0.contains(needle) }
            return hit ? item.index : nil
        }
    }
}
