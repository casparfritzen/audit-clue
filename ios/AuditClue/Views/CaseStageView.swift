// Adaptive scheme detail. On iPad checks and their exhibits share the available detail pane.
import SwiftUI

struct CaseStageView: View {
    @Environment(WorkbenchStore.self) private var store
    @Environment(TrayStore.self) private var tray
    @Environment(WorkbenchUIState.self) private var ui
    @Environment(EvidenceWorkspace.self) private var workspace
    @Environment(\.dynamicTypeSize) private var typeSize
    @State private var signalsOpen = false

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            topBar
            if workspace.isImported {
                StateMessage(title: "No schemes in this case", detail: "Open Evidence to review the imported files.")
            } else if let lead = store.lead {
                stage(lead)
            } else if store.hardFailure && store.leads.value == nil {
                ScrollView { OfflinePanel() }
            } else if let id = store.selectedLeadID, store.detail.isError {
                StateMessage(title: "Scheme unavailable", detail: store.detail.errorMessage) {
                    Button("Retry") { store.selectLead(id) }.buttonStyle(SecondaryButtonStyle())
                }
            } else if store.leads.isLoading || store.selectedLeadID != nil {
                StateMessage(title: "Loading scheme…", detail: nil, busy: true)
            } else {
                StateMessage(title: "No scheme selected", detail: "Choose a scheme from the queue.")
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .background(Theme.canvas).foregroundStyle(Theme.ink)
    }

    private var topBar: some View {
        HStack {
            if ui.isCompact {
                Button { ui.compactColumn = .sidebar } label: {
                    Label("Schemes", systemImage: "chevron.left").frame(minHeight: 44)
                }.buttonStyle(.plain)
            }
            Spacer()
            if !workspace.isImported, let lead = store.lead {
                let lane = LeadRules.lane(lead.summary, leadClaims: lead.claims, standing: store.claims.claims,
                                          inTray: tray.draft(for: store.dataset, leadId: lead.leadId) != nil, reading: lead.reading)
                HStack(spacing: 6) {
                    Circle().fill(lane.color).frame(width: 7, height: 7)
                    Text(lead.state == .lookalike ? "Cleared by records" : lane.label)
                }.font(Theme.ui(12, weight: .medium)).foregroundStyle(Theme.ink2)
                    .padding(.horizontal, 9).padding(.vertical, 5).background(Theme.buttonSecondary, in: Capsule())
                if !store.accuseLocked, let draft = tray.draft(for: store.dataset, leadId: lead.leadId), !draft.requiresReconciliation {
                    Button { ui.sheet = .draft } label: { Image(systemName: "square.and.pencil").frame(width: 44, height: 44) }
                        .accessibilityLabel("Edit queued draft")
                }
                if !lead.signals.isEmpty {
                    Button { signalsOpen = true } label: { Image(systemName: "info.circle").frame(width: 44, height: 44) }
                        .accessibilityLabel("Detector signals")
                        .sheet(isPresented: $signalsOpen) { signals(lead) }
                }
            }
        }.padding(.horizontal, 16).frame(minHeight: 44)
    }

    /// Lays out the scheme header, section switcher, evidence and drafting action.
    @ViewBuilder private func stage(_ lead: LeadDetail) -> some View {
        let tab = ui.tab(for: lead, dataset: store.dataset)
        let split = !ui.isCompact
        if store.detail.isError || store.leads.isError {
            Banner(tone: .warn, title: "Showing the last loaded scheme",
                   detail: store.detail.errorMessage ?? store.leads.errorMessage, actionLabel: "Retry", action: store.refreshAll)
        }
        ViewThatFits(in: .vertical) {
            VStack(spacing: 0) {
                CaseHeaderView(lead: lead).padding(.horizontal, 16)
                segments(lead, tab: tab, split: split)
                Divider()
                panels(lead, tab: tab, split: split).frame(minHeight: 140)
            }
            ScrollView {
                CaseHeaderView(lead: lead).padding(.horizontal, 16)
                segments(lead, tab: tab, split: split)
                panels(lead, tab: tab, split: split).frame(minHeight: 380)
            }
        }
        footer(lead)
    }

    /// Presents the three phone sections or the two combined tablet sections.
    private func segments(_ lead: LeadDetail, tab: StageTab, split: Bool) -> some View {
        HStack(spacing: 2) {
            ForEach(split ? [StageTab.checks, .entries] : StageTab.allCases) { item in
                Button {
                    ui.setTab(item, lead: lead, dataset: store.dataset)
                } label: {
                    Text(split && item == .checks ? "Checks and exhibits" : item.label)
                        .font(Theme.ui(15, weight: item == tab ? .semibold : .regular))
                        .foregroundStyle(item == tab ? Theme.ink : Theme.ink2)
                        .frame(maxWidth: .infinity, minHeight: 44)
                        .background(item == tab ? Theme.paper : .clear, in: RoundedRectangle(cornerRadius: 8))
                }.buttonStyle(.plain).accessibilityAddTraits(item == tab ? .isSelected : [])
            }
        }.padding(3).background(Theme.buttonSecondary, in: RoundedRectangle(cornerRadius: 11))
            .padding(.horizontal, 16).padding(.vertical, 10)
    }

    /// Keeps the tablet exhibit visible beside the checks that cite it.
    @ViewBuilder private func panels(_ lead: LeadDetail, tab: StageTab, split: Bool) -> some View {
        switch tab {
        case .entries:
            ScrollView { EntriesTableView(lead: lead) }.id(lead.leadId)
        case .exhibits:
            DocumentViewerView()
        case .checks:
            if split {
                HStack(alignment: .top, spacing: 0) {
                    ScrollView { ReadingPanelView(lead: lead) }.frame(maxWidth: .infinity)
                    Divider()
                    DocumentViewerView().frame(maxWidth: .infinity)
                }
            } else { ScrollView { ReadingPanelView(lead: lead) } }
        }
    }

    /// Routes a sent scheme to its claim and a queued scheme to its tray.
    private func footer(_ lead: LeadDetail) -> some View {
        let sent = lead.state == .accused
        let queued = tray.draft(for: store.dataset, leadId: lead.leadId) != nil
        let eligibility = DraftRules.evaluate(lead.reading)
        let canDraft = !store.accuseLocked && lead.state != .lookalike && eligibility.eligible
        let note: String = if sent { "Recorded in standing claims." }
            else if store.accuseLocked { "Accusations are locked on Final." }
            else if queued { "This draft is in your tray." }
            else if lead.state == .lookalike { lead.clearedReason ?? "This look-alike was cleared by records." }
            else if lead.documents.isEmpty { "Pull an entry to name an actor first." }
            else if !eligibility.eligible { eligibility.unmet.first ?? "Documentary proof required." }
            else if !eligibility.blocking.isEmpty { "A blocking check failed. Drafting needs an override." }
            else { "Documentary proof is ready." }
        let layout = typeSize.isAccessibilitySize ? AnyLayout(VStackLayout(alignment: .leading, spacing: 8))
            : AnyLayout(HStackLayout(alignment: .center, spacing: 10))
        return layout {
            Text(note).font(Theme.ui(13)).foregroundStyle(Theme.ink2).frame(maxWidth: .infinity, alignment: .leading)
            Button(sent ? "View claim" : queued ? "Open tray" : "Draft accusation") {
                if sent || queued {
                    ui.claimToReveal = sent ? LeadRules.decidingClaim(lead.summary, leadClaims: lead.claims, standing: store.claims.claims)?.id : nil
                    ui.showClaims = sent
                    ui.workbenchTab = .signOff
                    ui.compactColumn = .sidebar
                } else if canDraft { ui.sheet = .draft }
            }
            .buttonStyle(PrimaryButtonStyle()).disabled(!sent && !queued && !canDraft)
        }
        .padding(.horizontal, 16).padding(.vertical, 10)
        .background(Theme.canvas).overlay(alignment: .top) { Divider() }
    }

    /// Shows the detector’s original reasons and record paths on demand.
    private func signals(_ lead: LeadDetail) -> some View {
        NavigationStack {
            List(lead.signals, id: \.code) { signal in
                VStack(alignment: .leading, spacing: 5) {
                    Text(Format.humanize(signal.code)).font(Theme.ui(17, weight: .semibold))
                    Text(signal.summary).font(Theme.ui(15))
                    if !signal.recordPaths.isEmpty {
                        Text(signal.recordPaths.joined(separator: "\n")).font(Theme.mono(13)).textSelection(.enabled)
                    }
                }
            }
            .navigationTitle("Detector signals").navigationBarTitleDisplayMode(.inline)
            .toolbar { Button("Done") { signalsOpen = false } }
        }.presentationDetents([.medium, .large]).presentationDragIndicator(.visible)
    }
}
