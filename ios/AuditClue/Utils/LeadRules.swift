// LeadRules.swift
// Queue chip, queue lane and search text for a scheme, ported from
// `frontend/src/utils/leadState.ts` and the lane logic of `SchemeQueue.tsx`.
// The server `state` stays authoritative. The client adds only `in tray` (a local draft exists)
// and `correct` / `wrong` (the status of a standing claim on an accused scheme).

import Foundation

/// The four queue lanes of the v7 sidebar, in display order.
nonisolated enum QueueLane: String, CaseIterable, Identifiable, Sendable {
    case ready, review, docs, sent

    var id: String { rawValue }

    /// Lane heading.
    var label: String {
        switch self {
        case .ready: "Ready to draft"
        case .review: "Needs review"
        case .docs: "Needs documents"
        case .sent: "Sent"
        }
    }

    /// Lane dot tone.
    var tone: Tone {
        switch self {
        case .ready: .bad
        case .review: .warn
        case .docs: .mute
        case .sent: .ok
        }
    }
}

/// Pure functions that classify schemes for the queue.
nonisolated enum LeadRules {
    /// Picks the claim that decides the chip of an accused scheme. Withdrawn claims are ignored.
    static func decidingClaim(_ lead: LeadSummary, leadClaims: [Claim]?, standing: [Claim]?) -> Claim? {
        func live(_ claims: [Claim]) -> [Claim] { claims.filter { $0.status != .withdrawn } }
        if let leadClaims, !leadClaims.isEmpty {
            let own = live(leadClaims)
            return own.first { $0.status != .recorded } ?? own.first
        }
        guard let actor = lead.namedActor, let standing else { return nil }
        return live(standing).first { $0.employeeId == actor.employeeId }
    }

    /// Returns the chip for one queue card.
    static func chip(_ lead: LeadSummary, leadClaims: [Claim]?, standing: [Claim]?, inTray: Bool) -> QueueChip {
        switch lead.state {
        case .lookalike: return .lookalike
        case .accused:
            switch decidingClaim(lead, leadClaims: leadClaims, standing: standing)?.status {
            case .correct: return .correct
            case .wrong: return .wrong
            default: return .accused
            }
        default:
            if inTray { return .inTray }
            switch lead.state {
            case .noDocs: return .noDocs
            case .docsHeld: return .docsHeld
            case .actorNamed: return .actorNamed
            default: return .unknown
            }
        }
    }

    /// Classifies a non-lookalike scheme into one of the four queue lanes.
    static func lane(_ lead: LeadSummary, leadClaims: [Claim]?, standing: [Claim]?, inTray: Bool,
                     reading: Reading?) -> QueueLane {
        let chip = chip(lead, leadClaims: leadClaims, standing: standing, inTray: inTray)
        if chip == .accused || chip == .correct || chip == .wrong { return .sent }
        if !DraftRules.failedBlockingChecks(reading).isEmpty { return .review }
        if inTray || (lead.namedActor != nil && DraftRules.evaluate(reading).eligible) { return .ready }
        return lead.heldEntryCount > 0 || lead.namedActor != nil ? .review : .docs
    }

    /// Secondary caption under each scheme title.
    static func actorSubtitle(_ lead: LeadSummary, lane: QueueLane, inTray: Bool) -> String {
        if lane == .review { return "Blocked check" }
        if let actor = lead.namedActor {
            return inTray ? "In tray · \(actor.name)" : actor.name
        }
        return lead.heldEntryCount > 0 ? "Not read yet" : "No one yet"
    }

    /// Lower-case haystack for queue search: title, entity, people, IDs and known Entry numbers.
    static func searchText(_ lead: LeadSummary, entryNumbers: [String]?) -> String {
        var parts = [lead.title, lead.leadId, lead.entity.name ?? "", lead.entity.id ?? ""] + lead.typologies
        for actor in lead.ledgerActors {
            parts.append(actor.name)
            parts.append(actor.employeeId)
        }
        if let actor = lead.namedActor {
            parts.append(actor.name)
            parts.append(actor.employeeId)
        }
        parts.append(contentsOf: entryNumbers ?? [])
        return parts.joined(separator: " \n ").lowercased()
    }

    /// Caption for a cleared look-alike.
    static func lookalikeCaption(_ lead: LeadSummary) -> String {
        if let reason = lead.clearedReason, reason.range(of: "disclos", options: .caseInsensitive) != nil {
            return "Cleared by disclosure"
        }
        return "Cleared by records"
    }
}
