// WorkbenchUIState.swift
// Local, device-only UI state that the web keeps in `App.tsx`: the stage tab and the selected
// exhibit per scheme, the active quote jump, the Entry to open on arrival, which sheet is open,
// and which split-view column shows on iPhone. None of it reaches the server.

import Observation
import SwiftUI

/// The persistent workbench destinations shared by the phone and tablet shells.
enum WorkbenchTab: String, CaseIterable, Identifiable {
    case schemes, evidence, signOff
    var id: Self { self }
}

/// Sections of one scheme. The tablet displays checks and exhibits together.
enum StageTab: String, CaseIterable, Identifiable, Sendable {
    case checks, exhibits, entries
    var id: String { rawValue }
    var label: String { rawValue.capitalized }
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
    var workbenchTab: WorkbenchTab = .schemes
    var showClaims = false
    var claimToReveal: String?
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

    /// Remembers the operator’s section and maps exhibits into the combined iPad section.
    func tab(for lead: LeadDetail, dataset: DatasetKey) -> StageTab {
        let selected = tabByKey[Self.key(dataset, lead.leadId)] ?? .checks
        return !isCompact && selected == .exhibits ? .checks : selected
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

    /// Opens an exhibit in the phone segment or the tablet’s shared checks-and-exhibits section.
    func openDocument(_ documentId: String, lead: LeadDetail, dataset: DatasetKey) {
        activeQuote = nil
        docByKey[Self.key(dataset, lead.leadId)] = documentId
        setTab(isCompact ? .exhibits : .checks, lead: lead, dataset: dataset)
        compactColumn = .detail
    }

    /// Jumps to a quote in its exhibit.
    func focusQuote(_ quote: IndexedQuote, lead: LeadDetail, dataset: DatasetKey) {
        docByKey[Self.key(dataset, lead.leadId)] = quote.quote.documentId
        activeQuote = quote
        quoteJumpSeq += 1
        setTab(isCompact ? .exhibits : .checks, lead: lead, dataset: dataset)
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
