// TrayStore.swift
// Sign-off tray state, ported from `frontend/src/state/useTray.ts`: 0..10 local accusation
// drafts per dataset plus the latest batch of server receipts. Drafts never leave the device
// until the operator passes both factors. Only receipts associated with one frozen draft are shown and stored.

import CryptoKit
import Foundation
import Observation

/// One queued draft. `overridden` lists failed blocking checks the operator acknowledged.
struct TrayDraft: Codable, Identifiable, Hashable, Sendable {
    let id: String
    let leadId: String
    let leadTitle: String
    var draft: AccusationDraft
    var overridden: [String]
    /// Outcome of the last submission attempt when the draft stayed in the tray.
    var lastOutcome: ReceiptOutcome?
}

/// Reconciles an uncertain submission against the signed evidence, independent of array order.
enum StandingClaimMatch: Equatable {
    case exact(Claim)
    case ambiguous
    case absent

    /// Incomplete evidence and repeated exact matches require further review before a retry.
    static func find(_ draft: AccusationDraft, in claims: [Claim]) -> Self {
        let entries = Set(draft.transactionIds)
        let documents = Set(draft.documentIds)
        var matching: [Claim] = []
        var partial = false
        for claim in claims where claim.status != .withdrawn && claim.employeeId == draft.employeeId {
            let claimedEntries = Set(claim.transactionIds)
            let claimedDocuments = Set(claim.documentIds)
            if !entries.isEmpty, !documents.isEmpty, claimedEntries == entries, claimedDocuments == documents,
               claim.status != .unknown {
                matching.append(claim)
            } else if claimedEntries.isEmpty || claimedDocuments.isEmpty
                        || !entries.isDisjoint(with: claimedEntries) || !documents.isDisjoint(with: claimedDocuments) {
                partial = true
            }
        }
        if matching.count == 1, let claim = matching.first { return .exact(claim) }
        return matching.isEmpty && !partial ? .absent : .ambiguous
    }
}

/// Each row records the outcome that can be attributed to its frozen draft.
struct ReceiptBatch: Codable, Hashable, Sendable {
    enum Resolution: Codable, Hashable, Sendable {
        case receipt(Receipt)
        case missing
        case duplicate
        case employeeMismatch

        /// Only a validated server receipt can settle a submission.
        var outcome: ReceiptOutcome {
            if case .receipt(let answer) = self { return answer.outcome }
            return .deliveryUnknown
        }

        /// Explains why a response could not be attributed to this draft.
        var issue: String? {
            switch self {
            case .receipt: nil
            case .missing: "No receipt was returned for this draft."
            case .duplicate: "Multiple receipts used this draft’s batch position."
            case .employeeMismatch: "The receipt named a different employee at this batch position."
            }
        }
    }

    /// Keeps the frozen draft’s identity beside its validated receipt or the reason attribution failed.
    struct Row: Codable, Hashable, Identifiable, Sendable {
        let id: String
        let name: String
        let employeeId: String
        let resolution: Resolution
    }

    let receivedAt: Date
    // Older snapshots contain only a raw "receipts" array and no frozen identity to validate it against.
    private let validatedRows: [Row]?
    private let unassignedCount: Int?

    /// Returns attributable draft positions in signing order. Legacy snapshots have no positions to show.
    var rows: [Row] { validatedRows ?? [] }
    /// Counts positions with exactly one receipt for the submitted employee, including uncertain server outcomes.
    var receiptCount: Int { rows.filter { $0.resolution.issue == nil }.count }
    /// Explains legacy history without a frozen batch or receipts outside the submitted positions.
    var notice: String? {
        if validatedRows == nil { return "This earlier batch has no saved draft-to-receipt mapping. Check standing claims for its outcomes." }
        if let unassignedCount, unassignedCount > 0 {
            return "\(Format.plural(unassignedCount, "receipt")) outside the submitted batch. These outcomes could not be assigned."
        }
        return nil
    }

    /// Validates a server response once in submission order for display, persistence and settlement.
    init(submitted: [TrayDraft], receipts: [Receipt]) {
        receivedAt = .now
        let answers = Dictionary(grouping: receipts, by: \.index)
        unassignedCount = receipts.filter { !submitted.indices.contains($0.index) }.count
        validatedRows = submitted.enumerated().map { index, item in
            let atIndex = answers[index] ?? []
            let result: Resolution
            if let first = atIndex.first {
                if atIndex.count != 1 { result = .duplicate }
                else if first.employeeId != item.draft.employeeId { result = .employeeMismatch }
                else { result = .receipt(first) }
            } else { result = .missing }
            return Row(id: item.id, name: item.draft.name, employeeId: item.draft.employeeId, resolution: result)
        }
    }
}

/// Result of adding a draft.
enum AddDraftResult: Sendable {
    case added, replaced, full, unavailable
}

/// Manages tray drafts and receipt batches for both datasets.
@MainActor
@Observable
final class TrayStore {
    private(set) var drafts: [DatasetKey: [TrayDraft]] = [:]
    private(set) var batches: [DatasetKey: ReceiptBatch] = [:]

    private struct Snapshot: Codable {
        let drafts: [DatasetKey: [TrayDraft]]
        let batches: [DatasetKey: ReceiptBatch]
    }

    private let directory: URL
    private(set) var scope: URL?
    private(set) var storageError: String?
    private var unreadable = false

    /// An unbound store is in-memory for previews; the signed-in shell supplies its account and origin.
    init(directory: URL? = nil) {
        self.directory = directory ?? URL.applicationSupportDirectory.appending(path: "AuditClue/SignOff")
    }

    /// Clears the last operator's state before restoring the selected operator's protected file.
    func setScope(account: String?, backendURL: String) {
        let next: URL? = account.flatMap { account in
            guard !account.isEmpty else { return nil }
            let origin = backendURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
            let identity = account.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() + "\n" + origin
            let digest = SHA256.hash(data: Data(identity.utf8)).map { String(format: "%02x", $0) }.joined()
            return directory.appending(path: digest + ".json")
        }
        guard next != scope || unreadable else { return }
        scope = next
        drafts = [:]
        batches = [:]
        storageError = nil
        unreadable = false
        guard let next else { return }
        do {
            let snapshot = try JSONDecoder().decode(Snapshot.self, from: Data(contentsOf: next))
            drafts = snapshot.drafts
            batches = snapshot.batches
        } catch let error as CocoaError where error.code == .fileReadNoSuchFile {
            // This operator has not saved a tray on this backend yet.
        } catch {
            unreadable = true
            storageError = "The saved tray could not be opened. Unlock the device and reopen the workbench."
        }
    }

    /// Commits draft and receipt changes atomically, without persisting credentials or OTPs.
    @discardableResult private func save() -> Bool {
        guard !unreadable else { return false }
        guard let scope else { return true }
        do {
            try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
            var protectedDirectory = directory
            var values = URLResourceValues()
            values.isExcludedFromBackup = true
            try protectedDirectory.setResourceValues(values)
            let snapshot = Snapshot(drafts: drafts, batches: batches)
            try JSONEncoder().encode(snapshot).write(to: scope, options: [.atomic, .completeFileProtection])
            storageError = nil
            return true
        } catch {
            storageError = "The tray could not be saved on this device."
            return false
        }
    }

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
        guard dataset == .practice, !unreadable else { return .unavailable }
        let previous = drafts(for: dataset)
        var current = previous
        if let index = current.firstIndex(where: { $0.leadId == leadId }) {
            guard !current[index].requiresReconciliation else { return .unavailable }
            current[index].draft = draft
            current[index].overridden = overridden
            current[index].lastOutcome = nil
            drafts[dataset] = current
            guard save() else { drafts[dataset] = previous; return .unavailable }
            return .replaced
        }
        guard current.count < Config.DraftLimits.maxDrafts else { return .full }
        current.append(TrayDraft(id: UUID().uuidString, leadId: leadId, leadTitle: leadTitle, draft: draft,
                                 overridden: overridden, lastOutcome: nil))
        drafts[dataset] = current
        guard save() else { drafts[dataset] = previous; return .unavailable }
        return .added
    }

    /// Removes one draft.
    func remove(_ dataset: DatasetKey, draftId: String) {
        guard dataset == .practice, !unreadable else { return }
        let previous = drafts(for: dataset)
        drafts[dataset] = previous.filter { $0.id != draftId }
        if !save() { drafts[dataset] = previous }
    }

    /// Applies and returns the same validated receipt batch that the tray saves for later review.
    @discardableResult
    func applyReceipts(_ dataset: DatasetKey, submitted: [TrayDraft], receipts: [Receipt]) -> ReceiptBatch {
        let batch = ReceiptBatch(submitted: submitted, receipts: receipts)
        let outcomes = Dictionary(uniqueKeysWithValues: batch.rows.map { ($0.id, $0.resolution.outcome) })
        drafts[dataset] = drafts(for: dataset).compactMap { item in
            guard let outcome = outcomes[item.id] else { return item }
            guard !Self.settled.contains(outcome) else { return nil }
            var remaining = item
            remaining.lastOutcome = outcome
            return remaining
        }
        batches[dataset] = batch
        save()
        return batch
    }

    /// Flags drafts whose submission got no answer. A local warning, not a receipt.
    @discardableResult func markDeliveryUnknown(_ dataset: DatasetKey, draftIds: [String]) -> Bool {
        drafts[dataset] = drafts(for: dataset).map { item in
            var copy = item
            if draftIds.contains(item.id) { copy.lastOutcome = .deliveryUnknown }
            return copy
        }
        return save()
    }

    /// Clears interruption markers after an unverified OTP or explicit operator reconciliation.
    func clearDeliveryWarning(_ dataset: DatasetKey, draftIds: [String]) {
        drafts[dataset] = drafts(for: dataset).map { item in
            var copy = item
            if draftIds.contains(item.id) { copy.lastOutcome = nil }
            return copy
        }
        save()
    }
}

extension TrayDraft {
    /// Unknown outcomes require an operator to compare the draft with fresh standing claims.
    var requiresReconciliation: Bool {
        lastOutcome == .deliveryUnknown || lastOutcome == .unknown
    }
}
