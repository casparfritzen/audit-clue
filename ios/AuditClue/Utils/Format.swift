// Format.swift
// Display formatters for amounts, counts, timestamps and codes, ported from
// `frontend/src/utils/format.ts`. Every formatter returns an explicit placeholder ("—") for
// missing values instead of a guess.

import Foundation

/// Plain-text formatters shared by all views.
nonisolated enum Format {
    private static let usd: NumberFormatter = {
        let formatter = NumberFormatter()
        formatter.numberStyle = .currency
        formatter.currencyCode = "USD"
        formatter.locale = Locale(identifier: "en_US")
        formatter.minimumFractionDigits = 2
        formatter.maximumFractionDigits = 2
        return formatter
    }()

    private static let count: NumberFormatter = {
        let formatter = NumberFormatter()
        formatter.numberStyle = .decimal
        formatter.locale = Locale(identifier: "en_US")
        return formatter
    }()

    /// Formats a ledger amount as US dollars, e.g. `$31,014.83`.
    static func usd(_ amount: Double?) -> String {
        guard let amount, amount.isFinite else { return "—" }
        return usd.string(from: NSNumber(value: amount)) ?? "—"
    }

    /// Formats an integer count with thousands separators.
    static func count(_ value: Int?) -> String {
        guard let value else { return "—" }
        return count.string(from: NSNumber(value: value)) ?? String(value)
    }

    /// `1 entry` / `3 entries` style pluralisation.
    static func plural(_ value: Int, _ singular: String, _ pluralForm: String? = nil) -> String {
        "\(value) \(value == 1 ? singular : (pluralForm ?? singular + "s"))"
    }

    /// Parses an ISO 8601 timestamp with or without fractional seconds.
    static func parseISO(_ iso: String?) -> Date? {
        guard let iso, !iso.isEmpty else { return nil }
        if let date = try? Date(iso, strategy: .iso8601) { return date }
        let fractional = ISO8601DateFormatter()
        fractional.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        if let date = fractional.date(from: iso) { return date }
        let naive = DateFormatter()
        naive.locale = Locale(identifier: "en_US_POSIX")
        for pattern in ["yyyy-MM-dd'T'HH:mm:ss.SSSSSS", "yyyy-MM-dd'T'HH:mm:ss", "yyyy-MM-dd HH:mm:ss"] {
            naive.dateFormat = pattern
            if let date = naive.date(from: iso) { return date }
        }
        return nil
    }

    /// Local 24-hour clock time `HH:MM`, or "—".
    static func clock(_ iso: String?) -> String {
        guard let date = parseISO(iso) else { return "—" }
        return date.formatted(.dateTime.hour(.twoDigits(amPM: .omitted)).minute(.twoDigits))
    }

    /// Local 24-hour clock time with seconds `HH:MM:SS`, or "—".
    static func clockSeconds(_ iso: String?) -> String {
        guard let date = parseISO(iso) else { return "—" }
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.dateFormat = "HH:mm:ss"
        return formatter.string(from: date)
    }

    /// Local date and time, e.g. `28 Nov 18:02`.
    static func dateTime(_ iso: String?) -> String {
        guard let date = parseISO(iso) else { return "—" }
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_GB")
        formatter.dateFormat = "d MMM HH:mm"
        return formatter.string(from: date)
    }

    /// Scan duration, e.g. `0.7s`.
    static func seconds(_ value: Double?) -> String {
        guard let value, value.isFinite else { return "—" }
        return String(format: "%.1fs", value)
    }

    /// Seconds from `now` until an ISO timestamp. Negative when past, nil if unparsable.
    static func secondsUntil(_ iso: String?, now: Date) -> Int? {
        guard let date = parseISO(iso) else { return nil }
        return Int((date.timeIntervalSince(now)).rounded())
    }

    /// Turns a detector code such as `duplicate_double_paid_invoice` into sentence case.
    static func humanize(_ code: String) -> String {
        let text = code.replacingOccurrences(of: "[_-]+", with: " ", options: .regularExpression)
            .trimmingCharacters(in: .whitespaces)
        guard let first = text.first else { return code }
        return first.uppercased() + text.dropFirst()
    }

    /// Short format label for a Cortea MIME type.
    static func contentTypeLabel(_ contentType: String) -> String {
        let type = contentType.lowercased()
        if type.contains("csv") { return "CSV" }
        if type.contains("html") { return "HTML" }
        if type.contains("pdf") { return "PDF" }
        if type.contains("jpeg") || type.contains("jpg") { return "JPEG" }
        if type.contains("png") { return "PNG" }
        return "FILE"
    }
}
