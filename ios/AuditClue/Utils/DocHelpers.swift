// DocHelpers.swift
// Document presentation helpers shared by the checks table and exhibit views, ported from
// `frontend/src/utils/docHelpers.ts`. Everything works on plain-text arrays from the safe
// contract views. Nothing here parses or emits HTML.

import Foundation

/// One parsed message of a Cortea correspondence thread.
nonisolated struct MailMessage: Sendable, Hashable {
    let fromRaw: String
    let fromName: String
    let toName: String
    let sentLabel: String
    let subjectRaw: String
    let paragraphs: [String]
    let hasOwnSubject: Bool
}

/// A correspondence thread parsed from text blocks.
nonisolated struct MailThread: Sendable, Hashable {
    let subject: String
    let metaLine: String
    let messages: [MailMessage]
}

/// A change-history row split into shared prefix, removed, added and shared suffix.
nonisolated struct InlineDiff: Sendable, Hashable {
    let prefix: String
    let removed: String
    let added: String
    let suffix: String
}

/// Pure document helpers.
nonisolated enum DocHelpers {
    /// Exhibit letter (`A`, `B`, ...) for a zero-based document index.
    static func exhibitLetter(_ index: Int) -> String {
        index >= 0 && index < Config.exhibitLetters.count ? String(Config.exhibitLetters[index]) : String(index + 1)
    }

    /// Turns `entry_correspondence-33450.html` into `Correspondence`.
    static func displayName(_ filename: String) -> String {
        var cleaned = filename.replacingOccurrences(of: "\\.[A-Za-z0-9]+$", with: "", options: .regularExpression)
        cleaned = cleaned.replacingOccurrences(of: "-[A-Z0-9-]*\\d[\\w-]*$", with: "", options: .regularExpression)
        cleaned = cleaned.replacingOccurrences(of: "^entry_", with: "", options: .regularExpression)
        cleaned = cleaned.replacingOccurrences(of: "[_-]+", with: " ", options: .regularExpression)
            .trimmingCharacters(in: .whitespaces)
        guard let first = cleaned.first else { return filename }
        return first.uppercased() + cleaned.dropFirst()
    }

    /// Compact source label for the checks table `Source` column.
    static func shortSource(_ source: String?) -> String {
        guard let source, !source.isEmpty else { return "Server rule" }
        if source.hasPrefix("ledger") { return "Ledger" }
        if source.hasPrefix("GET") { return "Standing claims" }
        if source.hasPrefix("raw_data") { return "PBC cache" }
        return source.split(separator: "/").last.map(String.init) ?? source
    }

    /// Parses `YYYY-MM-DD[ HH:MM]` or `MM/DD/YYYY` into a local date.
    static func parseTimestamp(_ value: String?) -> Date? {
        guard let text = value?.trimmingCharacters(in: .whitespaces), !text.isEmpty else { return nil }
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = .current
        if let match = text.firstMatch(of: /^(\d{4})-(\d{2})-(\d{2})(?:[ T](\d{2}):(\d{2}))?/) {
            return calendar.date(from: DateComponents(
                year: Int(match.1), month: Int(match.2), day: Int(match.3),
                hour: match.4.flatMap { Int($0) } ?? 23, minute: match.5.flatMap { Int($0) } ?? 59))
        }
        if let match = text.firstMatch(of: /^(\d{2})\/(\d{2})\/(\d{4})$/) {
            return calendar.date(from: DateComponents(
                year: Int(match.3), month: Int(match.1), day: Int(match.2), hour: 23, minute: 59))
        }
        return nil
    }

    /// Parses `"Callum E. Northwood (Person ID P-5615)"` into a display name.
    static func mailParticipantName(_ raw: String?) -> String {
        let text = (raw ?? "").trimmingCharacters(in: .whitespaces)
        if let match = text.firstMatch(of: /^(.*?)\s*\(Person ID [^)]+\)/) {
            return String(match.1).trimmingCharacters(in: .whitespaces)
        }
        return text
    }

    /// Parses `"Callum E. Northwood (685615)"` into a name and an employee number.
    static func personLabel(_ raw: String?) -> (name: String, id: String) {
        let text = (raw ?? "").trimmingCharacters(in: .whitespaces)
        if let match = text.firstMatch(of: /^(.*?)\s*\((\d+)\)\s*$/) {
            return (String(match.1).trimmingCharacters(in: .whitespaces), String(match.2))
        }
        return (text.isEmpty ? "Unknown" : text, "")
    }

    /// Up to two uppercase initials, skipping middle initials like `E.`.
    static func initials(_ name: String) -> String {
        let parts = name.split(separator: " ").filter { word in
            guard let first = word.first else { return false }
            return first.isUppercase && !word.hasSuffix(".")
        }
        if parts.isEmpty { return String(name.prefix(2)).uppercased().isEmpty ? "?" : String(name.prefix(2)).uppercased() }
        if parts.count == 1 { return String(parts[0].prefix(2)).uppercased() }
        return "\(parts[0].first!)\(parts[parts.count - 1].first!)".uppercased()
    }

    /// Splits two strings into shared prefix/suffix and changed middle for change-history diffs.
    static func inlineDiff(_ before: String, _ after: String) -> InlineDiff {
        let b = Array(before), a = Array(after)
        var prefix = 0
        while prefix < b.count, prefix < a.count, b[prefix] == a[prefix] { prefix += 1 }
        var suffix = 0
        while suffix < b.count - prefix, suffix < a.count - prefix, b[b.count - 1 - suffix] == a[a.count - 1 - suffix] {
            suffix += 1
        }
        if prefix < 3 { prefix = 0 }
        if suffix < 3 { suffix = 0 }
        return InlineDiff(
            prefix: String(b[0..<prefix]),
            removed: String(b[prefix..<(b.count - suffix)]),
            added: String(a[prefix..<(a.count - suffix)]),
            suffix: suffix > 0 ? String(b[(b.count - suffix)...]) : "")
    }

    /// True when a CSV view is a Cortea entry change history.
    static func isChangeHistory(_ view: TableView) -> Bool {
        view.columns.first == "Changed at" && view.columns.contains("Old value") && view.columns.contains("New value")
    }

    /// True when text blocks form a Cortea mail thread.
    static func isMailThread(_ blocks: [TextBlock]) -> Bool {
        blocks.contains { if case .row(let cells) = $0 { return cells.first == "From" } else { return false } }
    }

    private static func stripReplyPrefix(_ subject: String) -> String {
        subject.replacingOccurrences(of: "^(re|fw|fwd):\\s*", with: "", options: [.regularExpression, .caseInsensitive])
            .trimmingCharacters(in: .whitespaces)
    }

    /// Parses correspondence blocks into thread messages.
    static func parseMailThread(_ blocks: [TextBlock]) -> MailThread? {
        guard isMailThread(blocks) else { return nil }
        var raw: [(header: [String: String], paragraphs: [String])] = []
        var preamble = "Correspondence"
        for (index, block) in blocks.enumerated() {
            if case .row(let cells) = block, cells.first == "From" {
                raw.append(([:], []))
            }
            guard !raw.isEmpty else {
                if case .paragraph(let text) = block, index == 0, text.count < 90 { preamble = text }
                continue
            }
            switch block {
            case .row(let cells):
                let key = (cells.first ?? "").trimmingCharacters(in: .whitespaces)
                let value = (cells.count > 1 ? cells[1] : "").trimmingCharacters(in: .whitespaces)
                if !key.isEmpty { raw[raw.count - 1].header[key] = value }
            case .paragraph(let text):
                if !text.trimmingCharacters(in: .whitespaces).isEmpty { raw[raw.count - 1].paragraphs.append(text) }
            }
        }
        guard let first = raw.first else { return nil }
        let threadSubject = stripReplyPrefix(first.header["Subject"] ?? "")
        var participants: [String] = []
        let labelFormatter = DateFormatter()
        labelFormatter.locale = Locale(identifier: "en_GB")
        labelFormatter.dateFormat = "EEE d MMM, HH:mm"
        let messages = raw.enumerated().map { index, message -> MailMessage in
            let fromName = mailParticipantName(message.header["From"])
            if !fromName.isEmpty, !participants.contains(fromName) { participants.append(fromName) }
            let sent = message.header["Sent"] ?? ""
            let subject = message.header["Subject"] ?? ""
            let normalized = stripReplyPrefix(subject)
            return MailMessage(
                fromRaw: message.header["From"] ?? "",
                fromName: fromName,
                toName: mailParticipantName(message.header["To"]),
                sentLabel: parseTimestamp(sent).map { labelFormatter.string(from: $0) } ?? sent,
                subjectRaw: subject,
                paragraphs: message.paragraphs,
                hasOwnSubject: index > 0 && !normalized.isEmpty && normalized != threadSubject)
        }
        let countText = Format.plural(messages.count, "message")
        let meta = participants.isEmpty ? countText : "\(countText) · \(participants.joined(separator: ", "))"
        return MailThread(subject: threadSubject.isEmpty ? preamble : threadSubject, metaLine: meta, messages: messages)
    }

    /// Exhibit heading from the loaded view, or a filename fallback.
    static func exhibitTitle(_ response: DocViewResponse?, filename: String) -> String {
        guard let response else { return displayName(filename) }
        switch response.view {
        case .table(let view):
            let document = view.meta.first { $0.key == "Document" }?.value.trimmingCharacters(in: .whitespaces) ?? ""
            return document.isEmpty ? displayName(filename) : document
        case .text(let blocks):
            if isMailThread(blocks) { return "Correspondence" }
            if case .paragraph(let text) = blocks.first, text.count < 90 { return text }
            return displayName(filename)
        case .image, .unsupported:
            return displayName(filename)
        }
    }
}
