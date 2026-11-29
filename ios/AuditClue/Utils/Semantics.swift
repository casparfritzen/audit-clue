// Semantics.swift
// Single source for semantic status rendering, ported from `frontend/src/utils/semantics.ts`.
// Every status maps to a tone, an SF Symbol glyph and a plain label, so color never carries
// meaning alone. Final-dataset wording never says "proven": a Final claim is "filed (pending)"
// until Cortea scores it at event end.

import Foundation

/// Semantic tone. Views map it to color (green / red / amber / grey).
nonisolated enum Tone: Sendable, Hashable {
    case ok, bad, warn, mute
}

/// Tone, glyph and label for one status value.
nonisolated struct Semantic: Sendable, Hashable {
    let tone: Tone
    let symbol: String
    let label: String
}

/// Lookup tables for every status enum in the contract.
nonisolated enum Semantics {
    /// Check result.
    static func check(_ status: CheckStatus) -> Semantic {
        switch status {
        case .pass: Semantic(tone: .ok, symbol: "checkmark", label: "Passed")
        case .fail: Semantic(tone: .bad, symbol: "xmark", label: "Failed")
        case .warn: Semantic(tone: .warn, symbol: "minus", label: "Warning")
        case .unknown: Semantic(tone: .mute, symbol: "questionmark.circle", label: "Unknown")
        }
    }

    /// Quote verification.
    static func quoteVerified(_ verified: QuoteVerified) -> Semantic {
        switch verified {
        case .textMatch: Semantic(tone: .ok, symbol: "checkmark", label: "Located")
        case .modelReadImage: Semantic(tone: .warn, symbol: "doc.viewfinder", label: "Read from scan")
        case .notFound: Semantic(tone: .bad, symbol: "exclamationmark.triangle", label: "Not found")
        case .unknown: Semantic(tone: .mute, symbol: "questionmark.circle", label: "Unknown")
        }
    }

    /// What a quote supports.
    static func quoteSupports(_ supports: QuoteSupports) -> String {
        switch supports {
        case .actor: "supports actor"
        case .scheme: "supports scheme"
        case .innocent: "supports innocent reading"
        case .unknown: "support unknown"
        }
    }

    /// Receipt outcome. On Final, `recorded` reads "Filed (pending)".
    static func receipt(_ outcome: ReceiptOutcome, dataset: DatasetKey) -> Semantic {
        switch outcome {
        case .correct: Semantic(tone: .ok, symbol: "checkmark.circle", label: "Correct")
        case .wrong: Semantic(tone: .bad, symbol: "xmark.circle", label: "Wrong")
        case .recorded:
            Semantic(tone: .warn, symbol: "clock", label: dataset == .final ? "Filed (pending)" : "Recorded")
        case .rejected: Semantic(tone: .bad, symbol: "nosign", label: "Rejected")
        case .deliveryUnknown: Semantic(tone: .warn, symbol: "questionmark.circle", label: "Delivery unknown")
        case .notSent: Semantic(tone: .mute, symbol: "minus.circle", label: "Not sent")
        case .unknown: Semantic(tone: .mute, symbol: "questionmark.circle", label: "Unknown outcome")
        }
    }

    /// Standing claim status. On Final, `recorded` reads "Filed (pending)".
    static func claim(_ status: ClaimStatus, dataset: DatasetKey) -> Semantic {
        switch status {
        case .correct: Semantic(tone: .ok, symbol: "checkmark.circle", label: "Correct")
        case .wrong: Semantic(tone: .bad, symbol: "xmark.circle", label: "Wrong")
        case .recorded:
            Semantic(tone: .warn, symbol: "clock", label: dataset == .final ? "Filed (pending)" : "Recorded")
        case .withdrawn: Semantic(tone: .mute, symbol: "minus.circle", label: "Withdrawn")
        case .unknown: Semantic(tone: .mute, symbol: "questionmark.circle", label: "Unknown status")
        }
    }

    /// PBC pull state of one Entry.
    static func pull(_ state: PullState) -> Semantic {
        switch state {
        case .notPulled: Semantic(tone: .mute, symbol: "circle", label: "Not pulled")
        case .held: Semantic(tone: .ok, symbol: "checkmark.circle", label: "Held")
        case .noEvidence: Semantic(tone: .mute, symbol: "circle.slash", label: "No evidence")
        case .unavailable: Semantic(tone: .warn, symbol: "exclamationmark.triangle", label: "Unavailable")
        case .unknown: Semantic(tone: .mute, symbol: "questionmark.circle", label: "Unknown")
        }
    }

    /// Queue state chip. On Final, an attributed scheme reads "Actor named", never "proven".
    static func queueChip(_ chip: QueueChip, dataset: DatasetKey) -> Semantic {
        switch chip {
        case .noDocs: Semantic(tone: .mute, symbol: "circle", label: "No documents")
        case .docsHeld: Semantic(tone: .mute, symbol: "doc.text", label: "Documents held")
        case .actorNamed:
            Semantic(tone: .warn, symbol: "person", label: dataset == .final ? "Actor named" : "Actor proven")
        case .inTray: Semantic(tone: .warn, symbol: "tray", label: "In tray")
        case .accused:
            Semantic(tone: .warn, symbol: "clock", label: dataset == .final ? "Filed (pending)" : "Accused")
        case .correct: Semantic(tone: .ok, symbol: "checkmark.circle", label: "Correct")
        case .wrong: Semantic(tone: .bad, symbol: "xmark.circle", label: "Wrong")
        case .lookalike: Semantic(tone: .mute, symbol: "circle.slash", label: "Look-alike")
        case .unknown: Semantic(tone: .mute, symbol: "questionmark.circle", label: "Unknown state")
        }
    }

    /// Word for the attributed actor. Practice says "proven"; Final says "named".
    static func actorWord(_ dataset: DatasetKey) -> String {
        dataset == .final ? "named" : "proven"
    }
}

/// Queue state chips. `inTray`, `correct` and `wrong` are derived in `LeadRules`.
nonisolated enum QueueChip: Sendable, Hashable {
    case noDocs, docsHeld, actorNamed, inTray, accused, correct, wrong, lookalike, unknown
}
