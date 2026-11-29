// DraftRules.swift
// Accusation draft rules from ui-spec.md §3.6, ported from `frontend/src/utils/draftRules.ts`.
// Drafting unlocks only on documentary proof. A failed blocking check never hides the draft
// action; it forces an explicit operator override instead.

import Foundation

/// Whether `[Draft accusation]` is enabled, and why not.
nonisolated struct DraftEligibility: Sendable, Hashable {
    let eligible: Bool
    /// Unmet conditions in plain words. Empty when eligible.
    let unmet: [String]
    /// Blocking checks with status `fail`. Each needs an operator override.
    let blocking: [ReadingCheck]
}

/// One check in the fixed render order. `reported` is false when the server omitted it.
nonisolated struct OrderedCheck: Sendable, Hashable, Identifiable {
    let check: ReadingCheck
    let reported: Bool
    var id: String { check.code }
}

/// Reasoning length state against the 50..4000 character bound.
nonisolated enum ReasoningState: Sendable {
    case short, ok, long
}

/// Pure draft-eligibility functions.
nonisolated enum DraftRules {
    /// All nine checks in the fixed order. A check the server omitted renders as `unknown`.
    /// Checks with codes this client does not know are appended after the nine.
    static func orderedChecks(_ reading: Reading) -> [OrderedCheck] {
        var byCode: [String: ReadingCheck] = [:]
        for check in reading.checks { byCode[check.code] = check }
        var ordered = Config.checkOrder.map { code in
            if let check = byCode[code] { return OrderedCheck(check: check, reported: true) }
            return OrderedCheck(
                check: ReadingCheck(code: code, status: .unknown, detail: "Not reported by the server.", source: nil),
                reported: false)
        }
        let known = Set(Config.checkOrder)
        ordered += reading.checks.filter { !known.contains($0.code) }.map { OrderedCheck(check: $0, reported: true) }
        return ordered
    }

    /// Blocking checks that failed.
    static func failedBlockingChecks(_ reading: Reading?) -> [ReadingCheck] {
        guard let reading else { return [] }
        return reading.checks.filter { Config.blockingChecks.contains($0.code) && $0.status == .fail }
    }

    /// True when a quote counts as located evidence (`text_match` or `model_read_image`).
    static func isLocated(_ quote: ReadingQuote) -> Bool {
        quote.verified == .textMatch || quote.verified == .modelReadImage
    }

    /// Evaluates the three unlock conditions: a named actor, at least one located actor quote,
    /// and `DOCS_HELD` = pass.
    static func evaluate(_ reading: Reading?) -> DraftEligibility {
        guard let reading else {
            return DraftEligibility(eligible: false, unmet: ["No reading yet"], blocking: [])
        }
        var unmet: [String] = []
        if reading.namedActor == nil { unmet.append("Reading names no actor") }
        if !reading.quotes.contains(where: { $0.supports == .actor && isLocated($0) }) {
            unmet.append("No located quote supports the actor")
        }
        if reading.checks.first(where: { $0.code == "DOCS_HELD" })?.status != .pass {
            unmet.append("DOCS_HELD is not pass")
        }
        return DraftEligibility(eligible: unmet.isEmpty, unmet: unmet, blocking: failedBlockingChecks(reading))
    }

    /// Validates reasoning length against the contract bound (trimmed).
    static func reasoningState(_ text: String) -> (length: Int, state: ReasoningState) {
        let length = text.trimmingCharacters(in: .whitespacesAndNewlines).count
        if length < Config.DraftLimits.reasoningMin { return (length, .short) }
        if length > Config.DraftLimits.reasoningMax { return (length, .long) }
        return (length, .ok)
    }

    /// Worst-status summary for a check group (`N failed`, `N warnings`, `N unknown`, `All passed`).
    static func groupSummary(_ items: [OrderedCheck]) -> String {
        let fails = items.filter { $0.check.status == .fail }.count
        if fails > 0 { return "\(fails) failed" }
        let warns = items.filter { $0.check.status == .warn }.count
        if warns > 0 { return Format.plural(warns, "warning") }
        let unknowns = items.filter { $0.check.status == .unknown }.count
        if unknowns > 0 { return "\(unknowns) unknown" }
        return "All passed"
    }
}
