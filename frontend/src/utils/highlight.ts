/**
 * Quote location helpers for the safe document viewer.
 * Quotes are matched as exact substrings of escaped text. The viewer never guesses a position:
 * when a quote is not located, the caller shows that fact in words.
 */
import type { Reading, ReadingQuote } from "../types/contract";

/** A reading quote plus its position in `reading.quotes`, used as a stable DOM anchor. */
export interface IndexedQuote extends ReadingQuote {
  index: number;
}

export interface TextSegment {
  text: string;
  /** Index of the quote that covers this segment, or null for plain text. */
  quoteIndex: number | null;
}

/** Adds the array index to every quote of a reading. */
export function indexQuotes(reading: Reading | null): IndexedQuote[] {
  return reading ? reading.quotes.map((quote, index) => ({ ...quote, index })) : [];
}

/** Quotes that cite one document and that the server did not mark `not_found`. */
export function locatableQuotes(quotes: IndexedQuote[], documentId: string): IndexedQuote[] {
  return quotes.filter(
    (quote) => quote.document_id === documentId && quote.verified !== "not_found" && quote.text.trim().length > 0
  );
}

/**
 * Splits text into plain and quoted segments by exact substring match.
 * When ranges overlap, the earlier start wins, then the longer quote.
 */
export function splitByQuotes(text: string, quotes: IndexedQuote[]): TextSegment[] {
  const ranges: Array<{ start: number; end: number; quoteIndex: number }> = [];
  for (const quote of quotes) {
    if (quote.text.length === 0) continue;
    let from = 0;
    while (from <= text.length) {
      const at = text.indexOf(quote.text, from);
      if (at === -1) break;
      ranges.push({ start: at, end: at + quote.text.length, quoteIndex: quote.index });
      from = at + quote.text.length;
    }
  }
  if (ranges.length === 0) return [{ text, quoteIndex: null }];

  ranges.sort((a, b) => a.start - b.start || b.end - a.end);
  const segments: TextSegment[] = [];
  let cursor = 0;
  for (const range of ranges) {
    if (range.start < cursor) continue;
    if (range.start > cursor) segments.push({ text: text.slice(cursor, range.start), quoteIndex: null });
    segments.push({ text: text.slice(range.start, range.end), quoteIndex: range.quoteIndex });
    cursor = range.end;
  }
  if (cursor < text.length) segments.push({ text: text.slice(cursor), quoteIndex: null });
  return segments;
}

function collapse(value: string): string {
  return value.replace(/\s+/g, " ").trim();
}

/**
 * Returns the indexes of quotes found in one table row.
 * A quote matches when one cell contains it, or when the cells joined by a common CSV
 * separator contain it. Whitespace runs are collapsed before comparison.
 */
export function rowQuoteMatches(cells: string[], quotes: IndexedQuote[]): number[] {
  if (quotes.length === 0) return [];
  const normalized = cells.map(collapse);
  const joined = [normalized.join(","), normalized.join(", "), normalized.join(" "), normalized.join(" | ")];
  const matches: number[] = [];
  for (const quote of quotes) {
    const needle = collapse(quote.text);
    if (needle.length === 0) continue;
    if (normalized.some((cell) => cell.includes(needle)) || joined.some((row) => row.includes(needle))) {
      matches.push(quote.index);
    }
  }
  return matches;
}
