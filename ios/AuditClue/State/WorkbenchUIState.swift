// WorkbenchUIState.swift
// Local, device-only UI state that the web keeps in `App.tsx`: the stage tab and the selected
// exhibit per scheme, the active quote jump, the Entry to open on arrival, which sheet is open,
// and which split-view column shows on iPhone. None of it reaches the server.

import Observation
import SwiftUI

/// The two stage tabs of a scheme.
enum StageTab: String, CaseIterable, Identifiable, Sendable {
    case checks, entries
    var id: String { rawValue }
    var label: String { self == .checks ? "Checks" : "Entries" }
}

/// Which modal surface is open.
enum ActiveSheet: String, Identifiable, Sendable {
    case tray, claims, draft, signOff, settings
    var id: String { rawValue }
}

/// Device-only workbench UI state.
@MainActor
@Observable
final class WorkbenchUIState {
    var tabByKey: [String: StageTab] = [:]
    var docByKey: [String: String] = [:]
    var activeQuote: IndexedQuote?
    var quoteJumpSeq = 0
    var openEntry: String?
    var sheet: ActiveSheet?
    var compactColumn: NavigationSplitViewColumn = .sidebar
    /// True when the window is horizontally compact (iPhone), read at the root of the split view.
    var isCompact = false
    /// Frozen batch for the sign-off sheet (drafts as they were when the operator opened it).
    var signOffBatch: [TrayDraft] = []
    var signOffDataset: DatasetKey = .practice

    /// Key for per-scheme state: `dataset:lead_id`.
    static func key(_ dataset: DatasetKey, _ leadId: String) -> String {
        "\(dataset.rawValue):\(leadId)"
    }

    /// Tab for a scheme: the operator's choice, else Checks when documents are held, else Entries.
    func tab(for lead: LeadDetail, dataset: DatasetKey) -> StageTab {
        tabByKey[Self.key(dataset, lead.leadId)] ?? (lead.documents.isEmpty ? .entries : .checks)
    }

    /// Selected exhibit for a scheme, falling back to the first held document.
    func documentId(for lead: LeadDetail, dataset: DatasetKey) -> String? {
        if let chosen = docByKey[Self.key(dataset, lead.leadId)],
           lead.documents.contains(where: { $0.documentId == chosen }) {
            return chosen
        }
        return lead.documents.first?.documentId
    }

    /// Sets the stage tab of a scheme.
    func setTab(_ tab: StageTab, lead: LeadDetail, dataset: DatasetKey) {
        tabByKey[Self.key(dataset, lead.leadId)] = tab
    }

    /// Opens one exhibit; on iPhone it pushes the document column.
    func openDocument(_ documentId: String, lead: LeadDetail, dataset: DatasetKey) {
        docByKey[Self.key(dataset, lead.leadId)] = documentId
        compactColumn = .detail
    }

    /// Jumps to a quote in its exhibit.
    func focusQuote(_ quote: IndexedQuote, lead: LeadDetail, dataset: DatasetKey) {
        docByKey[Self.key(dataset, lead.leadId)] = quote.quote.documentId
        activeQuote = quote
        quoteJumpSeq += 1
        compactColumn = .detail
    }

    /// Opens the Entries tab with one Entry expanded.
    func jumpToEntry(_ entryNumber: String, lead: LeadDetail, dataset: DatasetKey) {
        openEntry = entryNumber
        tabByKey[Self.key(dataset, lead.leadId)] = .entries
        compactColumn = .content
    }

    /// Clears per-scheme jump state on scheme or dataset change.
    func resetJumps() {
        activeQuote = nil
        openEntry = nil
    }
}
