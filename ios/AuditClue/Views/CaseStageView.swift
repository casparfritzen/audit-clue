// CaseStageView.swift
// Middle column, ported from `frontend/src/components/CaseStage.tsx` and the command bar of
// `App.tsx`: case header, the Checks / Entries switch, Re-read and Draft accusation actions,
// then the reading panel or the entries table. Default tab: Entries when 0 documents are held,
// Checks otherwise (ui-spec.md §3.2). Honest loading, unavailable and empty states.

import SwiftUI

/// Case stage for the selected scheme.
struct CaseStageView: View {
    @Environment(WorkbenchStore.self) private var store
    @Environment(TrayStore.self) private var tray
    @Environment(WorkbenchUIState.self) private var ui

    var body: some View {
        Group {
            if store.hardFailure && store.leads.value == nil {
                ScrollView { OfflinePanel() }
            } else if let lead = store.lead {
                stage(lead)
            } else if store.selectedLeadID != nil, store.detail.isError {
                StateMessage(title: "Scheme unavailable",
                             detail: store.detail.errorMessage ?? "The server could not load this scheme.") {
                    Button("Retry scheme") {
                        if let id = store.selectedLeadID { store.selectLead(id) }
                    }
                    .buttonStyle(PrimaryButtonStyle())
                    .padding(.top, 6)
                }
            } else if store.selectedLeadID != nil || store.leads.value == nil {
                StateMessage(title: "Loading scheme…", detail: nil, busy: true)
            } else {
                StateMessage(title: "No scheme selected",
                             detail: "The queue is empty for this dataset, or no scheme is selected.")
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .background(Theme.paper)
        .navigationTitle(store.lead?.title ?? "Scheme")
        .navigationBarTitleDisplayMode(.inline)
    }

    private func stage(_ lead: LeadDetail) -> some View {
        let tab = ui.tab(for: lead, dataset: store.dataset)
        let eligibility = DraftRules.evaluate(lead.reading)
        return ScrollViewReader { proxy in
            ScrollView {
                VStack(alignment: .leading, spacing: 0) {
                    staleBanner
                    CaseHeaderView(lead: lead, blockingCount: eligibility.blocking.count)
                        .padding(.horizontal, 16)
                        .padding(.top, 12)
                    controls(lead, tab: tab, eligibility: eligibility)
                        .padding(.horizontal, 16)
                        .padding(.vertical, 12)
                    Divider()
                    switch tab {
                    case .checks:
                        ReadingPanelView(lead: lead)
                    case .entries:
                        EntriesTableView(lead: lead)
                    }
                }
                .padding(.bottom, 80)
            }
            .onChange(of: ui.openEntry) { _, entry in
                guard let entry else { return }
                withAnimation { proxy.scrollTo("entry-\(entry)", anchor: .top) }
            }
        }
    }

    @ViewBuilder
    private var staleBanner: some View {
        let stale = store.bootCalls.filter { $0.failed && $0.hasValue }
        if let first = stale.first {
            Banner(tone: .bad, title: "Connection failed.",
                   detail: "\(stale.map { "GET \($0.path)" }.joined(separator: ", ")) failed (\(first.error ?? "error")). Values on screen are from the last successful load and may be out of date.",
                   actionLabel: "Retry connection", action: store.refreshAll)
        }
    }

    private func controls(_ lead: LeadDetail, tab: StageTab, eligibility: DraftEligibility) -> some View {
        let readingLoading = store.readingUI == .loading
        let inTray = tray.draft(for: store.dataset, leadId: lead.leadId) != nil
        return VStack(alignment: .leading, spacing: 10) {
            Picker("View", selection: Binding(get: { tab }, set: { ui.setTab($0, lead: lead, dataset: store.dataset) })) {
                Text("Checks · \(Format.plural(lead.documents.count, "doc"))").tag(StageTab.checks)
                Text("Entries · \(lead.entries.count)").tag(StageTab.entries)
            }
            .pickerStyle(.segmented)

            HStack(spacing: 8) {
                Button(readingLoading ? "Reading…" : (lead.reading == nil ? "Run reading" : "Re-read")) {
                    store.runReading(force: lead.reading != nil)
                }
                .buttonStyle(SecondaryButtonStyle())
                .disabled(lead.documents.isEmpty || readingLoading)

                Button(inTray ? "Edit draft" : "Draft accusation") {
                    ui.sheet = .draft
                }
                .buttonStyle(PrimaryButtonStyle())
                .disabled(!eligibility.eligible)
                .accessibilityHint(eligibility.unmet.joined(separator: ", "))
            }
            if !eligibility.eligible, lead.reading != nil {
                Text("Draft locked — \(eligibility.unmet.joined(separator: ", ")).")
                    .font(.system(size: 13)).foregroundStyle(Theme.ink3)
            } else if inTray {
                Text("In the sign-off tray.").font(.system(size: 13)).foregroundStyle(Theme.warn)
            }
        }
    }
}
