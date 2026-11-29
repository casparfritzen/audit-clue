// SchemeQueueView.swift
// Left column, ported from `frontend/src/components/SchemeQueue.tsx`: header with dataset
// switch and locks, search by person / entity / Entry number, the four status lanes in server
// order (Ready to draft, Needs review, Needs documents, Sent), the collapsed look-alikes section,
// and the Sign-off / Claims footer. No scores are shown; counts come from the server lists.

import SwiftUI

/// Scheme queue column.
struct SchemeQueueView: View {
    @Environment(WorkbenchStore.self) private var store
    @Environment(TrayStore.self) private var tray
    @Environment(WorkbenchUIState.self) private var ui
    @State private var query = ""
    @State private var closedLanes: Set<QueueLane> = []
    @State private var lookalikesOpen = false

    var body: some View {
        List {
            Section {
                HeaderBar()
            }
            .listRowBackground(Theme.paper)

            content
        }
        .listStyle(.sidebar)
        .scrollContentBackground(.hidden)
        .background(Theme.canvas)
        .searchable(text: $query, placement: .sidebar, prompt: "Person, entity or Entry number")
        .onChange(of: wantsEntrySearch) { _, wants in if wants { store.ensureEntryIndex() } }
        .refreshable { store.refreshAll() }
        .navigationTitle("Schemes")
        .navigationBarTitleDisplayMode(.inline)
        .safeAreaInset(edge: .bottom) { footer }
    }

    /// Selects a scheme. On iPhone it also pushes the case screen; the store's first-scheme
    /// preselection at launch does not, because only a tap calls this.
    private func select(_ leadId: String) {
        if leadId != store.selectedLeadID { store.selectLead(leadId) }
        ui.compactColumn = .content
    }

    /// One tappable queue card with an explicit selected state (iPad only; iPhone pushes).
    private func row(_ lead: LeadSummary, subtitle: String, muted: Bool = false) -> some View {
        let selected = !ui.isCompact && lead.leadId == store.selectedLeadID
        return Button { select(lead.leadId) } label: {
            QueueRow(lead: lead, subtitle: subtitle, muted: muted)
                .frame(maxWidth: .infinity, alignment: .leading)
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .listRowBackground(selected ? Theme.selected : Theme.canvas)
        .accessibilityAddTraits(selected ? .isSelected : [])
    }

    private var needle: String { query.trimmingCharacters(in: .whitespaces).lowercased() }

    private var wantsEntrySearch: Bool {
        needle.firstMatch(of: /\d{3,}/) != nil
    }

    @ViewBuilder
    private var content: some View {
        if let list = store.leads.value {
            let trayIds = Set(tray.drafts(for: store.dataset).map(\.leadId))
            let visibleLeads = list.leads.filter(matches)
            let visibleLookalikes = list.lookalikes.filter(matches)

            if wantsEntrySearch && store.entryIndex.building {
                Text("Indexing entries: \(store.entryIndex.done) / \(store.entryIndex.total)")
                    .font(.system(size: 13)).foregroundStyle(Theme.ink3)
            }
            if store.leads.isError, let message = store.leads.errorMessage {
                Banner(tone: .bad, title: "Queue refresh failed",
                       detail: "\(message). The list below is from the last successful load.",
                       actionLabel: "Retry", action: store.refreshAll)
                    .listRowInsets(EdgeInsets())
            }

            ForEach(lanes(visibleLeads, trayIds: trayIds), id: \.lane) { group in
                Section(isExpanded: laneBinding(group.lane)) {
                    ForEach(group.items) { lead in
                        row(lead, subtitle: LeadRules.actorSubtitle(
                            lead, lane: group.lane, inTray: trayIds.contains(lead.leadId)))
                    }
                } header: {
                    HStack(spacing: 6) {
                        Circle().fill(Theme.color(group.lane.tone)).frame(width: 7, height: 7)
                            .accessibilityHidden(true)
                        Text(group.lane == .sent && store.dataset == .final ? "Filed (pending)" : group.lane.label)
                        Spacer()
                        Text("\(group.items.count)").font(Theme.mono(12)).foregroundStyle(Theme.ink3)
                    }
                }
            }

            if visibleLeads.isEmpty {
                Text(list.leads.isEmpty ? "The server returned no schemes for this dataset." : "No scheme matches.")
                    .font(.system(size: 14)).foregroundStyle(Theme.ink3)
            }

            if !visibleLookalikes.isEmpty {
                Section(isExpanded: Binding(get: { lookalikesOpen || !needle.isEmpty },
                                            set: { lookalikesOpen = $0 })) {
                    ForEach(visibleLookalikes) { lead in
                        row(lead, subtitle: LeadRules.lookalikeCaption(lead), muted: true)
                    }
                } header: {
                    Text("\(Format.plural(visibleLookalikes.count, "look-alike")) cleared by records")
                }
            }
        } else if store.leads.isError {
            OfflinePanel(compact: true)
        } else {
            ForEach(0..<4, id: \.self) { _ in
                QueueRow.placeholder
            }
            .accessibilityLabel("Loading schemes")
        }
    }

    private func matches(_ lead: LeadSummary) -> Bool {
        needle.isEmpty || LeadRules.searchText(lead, entryNumbers: store.entryIndex.byLead[lead.leadId]).contains(needle)
    }

    private func laneBinding(_ lane: QueueLane) -> Binding<Bool> {
        Binding(
            get: { !closedLanes.contains(lane) || !needle.isEmpty },
            set: { open in if open { closedLanes.remove(lane) } else { closedLanes.insert(lane) } })
    }

    private func lanes(_ leads: [LeadSummary], trayIds: Set<String>) -> [(lane: QueueLane, items: [LeadSummary])] {
        var buckets: [QueueLane: [LeadSummary]] = [:]
        for lead in leads {
            let lane = LeadRules.lane(lead, leadClaims: store.leadClaims[lead.leadId], standing: store.claims.claims,
                                      inTray: trayIds.contains(lead.leadId), reading: store.leadReadings[lead.leadId])
            buckets[lane, default: []].append(lead)
        }
        return QueueLane.allCases.compactMap { lane in
            guard let items = buckets[lane], !items.isEmpty else { return nil }
            return (lane, items)
        }
    }

    private var footer: some View {
        let trayCount = tray.drafts(for: store.dataset).count
        return HStack(spacing: 8) {
            Button {
                ui.sheet = .tray
            } label: {
                footerTile(symbol: "tray", title: "Sign-off",
                           value: "\(trayCount)/\(Config.DraftLimits.maxDrafts)",
                           valueColor: trayCount > 0 ? Theme.roseInk : Theme.ink)
            }
            Button {
                ui.sheet = .claims
                Task { await store.refreshClaims() }
            } label: {
                footerTile(symbol: "scroll", title: "Claims",
                           value: store.claims.claims.map { String($0.count) } ?? "—", valueColor: Theme.ink)
            }
        }
        .buttonStyle(.plain)
        .padding(.horizontal, 12)
        .padding(.vertical, 8)
        .background(.bar)
    }

    private func footerTile(symbol: String, title: String, value: String, valueColor: Color) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Label(title, systemImage: symbol).font(.system(size: 13)).foregroundStyle(Theme.ink2)
            Text(value).font(Theme.mono(15, weight: .semibold)).foregroundStyle(valueColor)
        }
        .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
        .padding(.horizontal, 10)
        .padding(.vertical, 6)
        .background(Theme.paper, in: RoundedRectangle(cornerRadius: 8))
        .overlay(RoundedRectangle(cornerRadius: 8).stroke(Theme.cardBorder))
        .accessibilityElement(children: .combine)
    }
}

/// One scheme card in the queue.
private struct QueueRow: View {
    let lead: LeadSummary
    let subtitle: String
    var muted = false

    var body: some View {
        VStack(alignment: .leading, spacing: 3) {
            Text(lead.title)
                .font(.system(size: 15, weight: .medium))
                .foregroundStyle(muted ? Theme.ink2 : Theme.ink)
                .lineLimit(2)
            HStack(spacing: 6) {
                Text(subtitle).font(.system(size: 13)).foregroundStyle(Theme.ink3).lineLimit(1)
                Spacer(minLength: 4)
                if !muted {
                    Text(Format.usd(lead.exposureAmount)).font(Theme.mono(12)).foregroundStyle(Theme.ink2)
                }
            }
        }
        .padding(.vertical, 3)
    }

    /// Grey placeholder row shown while `/leads` loads.
    static var placeholder: some View {
        VStack(alignment: .leading, spacing: 6) {
            RoundedRectangle(cornerRadius: 4).fill(Theme.line).frame(height: 14)
            RoundedRectangle(cornerRadius: 4).fill(Theme.line).frame(width: 140, height: 11)
        }
        .padding(.vertical, 6)
    }
}
