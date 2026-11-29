// TrayStore.swift
// Sign-off tray state, ported from `frontend/src/state/useTray.ts`: 0..10 local accusation
// drafts per dataset plus the latest batch of server receipts. Drafts never leave the device
// until the operator passes both factors. Receipts are stored exactly as the server sent them.

import Foundation
import Observation

/// One queued draft. `overridden` lists failed blocking checks the operator acknowledged.
struct TrayDraft: Identifiable, Hashable, Sendable {
    let id: String
    let leadId: String
    let leadTitle: String
    var draft: AccusationDraft
    var overridden: [String]
    /// Outcome of the last submission attempt when the draft stayed in the tray.
    var lastOutcome: ReceiptOutcome?
}

/// Receipts of one confirmed batch, with the local time they arrived.
struct ReceiptBatch: Hashable, Sendable {
    let receivedAt: Date
    let receipts: [Receipt]
}

/// Result of adding a draft.
enum AddDraftResult: Sendable {
    case added, replaced, full
}

/// Manages tray drafts and receipt batches for both datasets.
@MainActor
@Observable
final class TrayStore {
    private(set) var drafts: [DatasetKey: [TrayDraft]] = [:]
    private(set) var batches: [DatasetKey: ReceiptBatch] = [:]

    /// Outcomes after which a draft leaves the tray: Cortea answered for it.
    private static let settled: Set<ReceiptOutcome> = [.correct, .wrong, .recorded]

    /// Drafts of one dataset, in queue order.
    func drafts(for dataset: DatasetKey) -> [TrayDraft] {
        drafts[dataset] ?? []
    }

    /// The draft of one scheme, if queued.
    func draft(for dataset: DatasetKey, leadId: String) -> TrayDraft? {
        drafts(for: dataset).first { $0.leadId == leadId }
    }

    /// Adds a draft, or replaces the draft of the same scheme. Refuses an 11th draft.
    func add(_ dataset: DatasetKey, leadId: String, leadTitle: String, draft: AccusationDraft,
             overridden: [String]) -> AddDraftResult {
        var current = drafts(for: dataset)
        if let index = current.firstIndex(where: { $0.leadId == leadId }) {
            current[index].draft = draft
            current[index].overridden = overridden
            current[index].lastOutcome = nil
            drafts[dataset] = current
            return .replaced
        }
        guard current.count < Config.DraftLimits.maxDrafts else { return .full }
        current.append(TrayDraft(id: UUID().uuidString, leadId: leadId, leadTitle: leadTitle, draft: draft,
                                 overridden: overridden, lastOutcome: nil))
        drafts[dataset] = current
        return .added
    }

    /// Removes one draft.
    func remove(_ dataset: DatasetKey, draftId: String) {
        drafts[dataset] = drafts(for: dataset).filter { $0.id != draftId }
    }

    /// Stores a receipt batch. Drafts with a settled outcome leave the tray; others stay with
    /// their last outcome so the operator reconciles before a resend.
    /// - Parameter batchDraftIds: Draft IDs in submission order (receipt `index` order).
    func applyReceipts(_ dataset: DatasetKey, batchDraftIds: [String], receipts: [Receipt]) {
        var outcomeByDraft: [String: ReceiptOutcome] = [:]
        for receipt in receipts where batchDraftIds.indices.contains(receipt.index) {
            outcomeByDraft[batchDraftIds[receipt.index]] = receipt.outcome
        }
        drafts[dataset] = drafts(for: dataset)
            .filter { item in
                guard let outcome = outcomeByDraft[item.id] else { return true }
                return !Self.settled.contains(outcome)
            }
            .map { item in
                var copy = item
                if let outcome = outcomeByDraft[item.id] { copy.lastOutcome = outcome }
                return copy
            }
        batches[dataset] = ReceiptBatch(receivedAt: .now, receipts: receipts)
    }

    /// Flags drafts whose submission got no answer. A local warning, not a receipt.
    func markDeliveryUnknown(_ dataset: DatasetKey, draftIds: [String]) {
        drafts[dataset] = drafts(for: dataset).map { item in
            var copy = item
            if draftIds.contains(item.id) { copy.lastOutcome = .deliveryUnknown }
            return copy
        }
    }
}
