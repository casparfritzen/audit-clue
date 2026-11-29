// DraftComposerView.swift
// Accusation draft sheet, ported from `frontend/src/components/DraftComposer.tsx`. It starts from
// the server-assembled `draft_reasoning` (or the queued draft when editing), validates reasoning
// length (50..4000), cited Entry numbers (1..100) and held documents (1..20) live, makes the
// operator acknowledge any failed blocking check, and queues the draft locally in the tray.
// Nothing is sent to the server from here.

import SwiftUI

/// Draft composer for the selected scheme.
struct DraftComposerView: View {
    @Environment(WorkbenchStore.self) private var store
    @Environment(TrayStore.self) private var tray
    @Environment(EvidenceWorkspace.self) private var workspace
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            if !workspace.isImported, !store.accuseLocked, let lead = store.lead, lead.state != .accused, lead.state != .lookalike,
               let reading = lead.reading, DraftRules.evaluate(reading).eligible, let actor = reading.namedActor {
                DraftForm(lead: lead, reading: reading, actor: actor,
                          existing: tray.draft(for: store.dataset, leadId: lead.leadId))
            } else {
                StateMessage(title: "Draft unavailable",
                             detail: store.accuseLocked ? "The Final case is read-only." : "A draft needs verified documentary evidence for the selected actor.")
                    .toolbar {
                        ToolbarItem(placement: .cancellationAction) { Button("Close") { dismiss() } }
                    }
            }
        }
    }
}

/// The editable draft form.
private struct DraftForm: View {
    @Environment(WorkbenchStore.self) private var store
    @Environment(TrayStore.self) private var tray
    @Environment(EvidenceWorkspace.self) private var workspace
    @Environment(\.dismiss) private var dismiss
    let lead: LeadDetail
    let reading: Reading
    let actor: Person
    let existing: TrayDraft?

    @State private var reasoning = ""
    @State private var entries: Set<String> = []
    @State private var documents: Set<String> = []
    @State private var acknowledged = false
    @State private var trayFull = false
    @State private var saveError: String?
    @State private var showEntries = false
    @State private var showDocuments = false
    @State private var loaded = false

    private var blocking: [ReadingCheck] { DraftRules.failedBlockingChecks(reading) }
    private var heldEntries: [String] { lead.entries.filter { $0.pull == .held }.map(\.entryNumber) }

    var body: some View {
        let text = DraftRules.reasoningState(reasoning)
        let entriesValid = (1...Config.DraftLimits.maxEntries).contains(entries.count)
        let docsValid = (1...Config.DraftLimits.maxDocuments).contains(documents.count)
        let full = existing == nil && tray.drafts(for: store.dataset).count >= Config.DraftLimits.maxDrafts
        let canSubmit = !workspace.isImported && !store.accuseLocked && existing?.requiresReconciliation != true && text.state == .ok && entriesValid && docsValid && (blocking.isEmpty || acknowledged) && !full

        Form {
            Section {
                VStack(alignment: .leading, spacing: 4) {
                    HStack(alignment: .firstTextBaseline, spacing: 6) {
                        Text(actor.name).font(Theme.ui(22, weight: .bold)).foregroundStyle(Theme.ink)
                        Text("#\(actor.employeeId)").font(Theme.mono(14)).foregroundStyle(Theme.ink2)
                    }
                    Text([actor.title, Format.plural(entries.count, "entry", "entries"), Format.plural(documents.count, "document")].compactMap { $0 }.joined(separator: " · "))
                        .font(Theme.ui(13)).foregroundStyle(Theme.ink2)
                }
            }

            if !blocking.isEmpty {
                Section {
                    Banner(tone: .bad,
                           title: blocking.count == 1 ? "\(Config.checkLabel(blocking[0].code)) failed"
                               : "\(blocking.count) checks failed",
                           detail: blocking.map { check in
                               check.source.map { "\(check.detail)\n\($0)" } ?? check.detail
                           }.joined(separator: "\n\n"))
                        .listRowInsets(EdgeInsets())
                    Toggle("Override this check for this draft", isOn: $acknowledged)
                        .font(Theme.ui(15))
                }
            }

            Section {
                TextEditor(text: $reasoning)
                    .font(Theme.ui(15))
                    .frame(minHeight: 200)
                    .autocorrectionDisabled()
                HStack {
                    if reasoning != reading.draftReasoning {
                        Button("Reset to server text") { reasoning = reading.draftReasoning }
                            .font(Theme.ui(14))
                    }
                    Spacer()
                    Text("\(Format.count(text.length)) / \(Format.count(Config.DraftLimits.reasoningMax))")
                        .font(Theme.mono(13))
                        .foregroundStyle(text.state == .ok ? Theme.ink3 : Theme.bad)
                        .accessibilityLabel("\(text.length) of \(Config.DraftLimits.reasoningMax) characters")
                }
            } header: {
                Text("Reasoning")
            } footer: {
                Text("Assembled by the server from verified quotes, entries and held documents. Keep \(Config.DraftLimits.reasoningMin)–\(Format.count(Config.DraftLimits.reasoningMax)) characters.")
            }

            Section {
                DisclosureGroup("Entry numbers · \(entries.count)", isExpanded: $showEntries) {
                    ForEach(lead.entries) { entry in
                        Toggle(isOn: binding(entry.entryNumber, in: $entries)) {
                            HStack {
                                Text(entry.entryNumber).font(Theme.mono(14))
                                Spacer()
                                Text(Format.usd(entry.amount)).font(Theme.mono(12)).foregroundStyle(Theme.ink2)
                            }
                        }
                    }
                    HStack {
                        Button("Held only") { entries = Set(heldEntries) }
                        Spacer()
                        Button("All") {
                            entries = Set(lead.entries.prefix(Config.DraftLimits.maxEntries).map(\.entryNumber))
                        }
                    }.buttonStyle(.borderless).frame(minHeight: 44)
                }
                DisclosureGroup("Held documents · \(documents.count)", isExpanded: $showDocuments) {
                    ForEach(lead.documents) { doc in
                        Toggle(isOn: binding(doc.documentId, in: $documents)) {
                            VStack(alignment: .leading, spacing: 2) {
                                Text(doc.filename).font(Theme.ui(14))
                                Text(doc.documentId).font(Theme.mono(12)).foregroundStyle(Theme.ink3)
                            }
                        }
                    }
                }
            }
            if let saveError { Text(saveError).foregroundStyle(Theme.bad) }
            if !entriesValid || !docsValid || full || trayFull {
                Section {
                    VStack(alignment: .leading, spacing: 4) {
                        if entries.isEmpty { Text("Select at least 1 Entry number.") }
                        if entries.count > Config.DraftLimits.maxEntries {
                            Text("Select at most \(Config.DraftLimits.maxEntries) Entry numbers.")
                        }
                        if documents.isEmpty { Text("Select at least 1 held document.") }
                        if documents.count > Config.DraftLimits.maxDocuments {
                            Text("Select at most \(Config.DraftLimits.maxDocuments) held documents.")
                        }
                        if full || trayFull {
                            Text("Tray is full (\(Config.DraftLimits.maxDrafts) of \(Config.DraftLimits.maxDrafts)). Remove a draft first.")
                        }
                    }
                    .font(Theme.ui(14))
                    .foregroundStyle(Theme.bad)
                }
            }
        }
        .navigationTitle(existing == nil ? "Draft accusation" : "Edit draft")
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
        }
        .safeAreaInset(edge: .bottom) {
            Button { submit() } label: { Text(existing == nil ? "Add to tray" : "Update draft").frame(maxWidth: .infinity) }
                .buttonStyle(PrimaryButtonStyle()).disabled(!canSubmit).padding(16).background(Theme.canvas)
        }
        .scrollContentBackground(.hidden).background(Theme.canvas)
        .onAppear(perform: load)
    }

    /// Binds an entry or document toggle to membership in the draft’s selected IDs.
    private func binding(_ value: String, in set: Binding<Set<String>>) -> Binding<Bool> {
        Binding(
            get: { set.wrappedValue.contains(value) },
            set: { on in if on { set.wrappedValue.insert(value) } else { set.wrappedValue.remove(value) } })
    }

    /// Restores a queued draft, or starts from the reading’s reasoning and held evidence.
    private func load() {
        guard !loaded else { return }
        loaded = true
        if let existing {
            reasoning = existing.draft.reasoning
            entries = Set(existing.draft.transactionIds)
            documents = Set(existing.draft.documentIds)
            acknowledged = !blocking.isEmpty && blocking.allSatisfy { existing.overridden.contains($0.code) }
        } else {
            reasoning = reading.draftReasoning
            entries = Set(heldEntries)
            let held = Set(lead.documents.map(\.documentId))
            let cited = reading.quotes.filter { $0.verified != .notFound && held.contains($0.documentId) }.map(\.documentId)
            let base = cited.isEmpty ? lead.documents.map(\.documentId) : cited
            documents = Set(base.prefix(Config.DraftLimits.maxDocuments))
        }
    }

    /// Rechecks the active reading, cited evidence and override before saving the draft to the local tray.
    private func submit() {
        guard !workspace.isImported, !store.accuseLocked, let current = store.lead,
              current.leadId == lead.leadId, current.state != .accused, current.state != .lookalike,
              current.reading == reading, DraftRules.evaluate(current.reading).eligible,
              DraftRules.reasoningState(reasoning).state == .ok, blocking.isEmpty || acknowledged,
              entries.isSubset(of: Set(lead.entries.map(\.entryNumber))),
              documents.isSubset(of: Set(lead.documents.map(\.documentId))),
              (1...Config.DraftLimits.maxEntries).contains(entries.count),
              (1...Config.DraftLimits.maxDocuments).contains(documents.count) else { return }
        let draft = AccusationDraft(
            name: actor.name,
            employeeId: actor.employeeId,
            transactionIds: lead.entries.map(\.entryNumber).filter(entries.contains),
            documentIds: lead.documents.map(\.documentId).filter(documents.contains),
            reasoning: reasoning.trimmingCharacters(in: .whitespacesAndNewlines))
        let result = tray.add(store.dataset, leadId: lead.leadId, leadTitle: lead.title, draft: draft,
                              overridden: blocking.map(\.code))
        switch result {
        case .unavailable:
            saveError = tray.storageError ?? "Reconcile this draft in the sign-off tray before editing it."
        case .full:
            trayFull = true
        case .added, .replaced:
            let count = tray.drafts(for: store.dataset).count
            store.showLocalNotice(LocalNotice(
                title: result == .replaced ? "Draft updated." : "Added to the sign-off tray.",
                detail: "\(count) of \(Config.DraftLimits.maxDrafts) queued."))
            dismiss()
        }
    }
}
