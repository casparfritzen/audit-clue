// The searchable case queue groups server-reported schemes by their next audit decision.
import SwiftUI

struct SchemeQueueView: View {
    @Environment(WorkbenchStore.self) private var store
    @Environment(TrayStore.self) private var tray
    @Environment(WorkbenchUIState.self) private var ui
    @Environment(EvidenceWorkspace.self) private var workspace
    @Environment(AuthService.self) private var auth
    let onCases: () -> Void
    let onAccount: () -> Void

    @State private var query = ""
    @State private var closedLanes: Set<QueueLane> = []
    @State private var showCleared = false
    private var needle: String { query.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() }

    var body: some View {
        ScrollView {
            LazyVStack(alignment: .leading, spacing: 14) {
                HStack(spacing: 10) {
                    caseButton
                    Button(action: onAccount) {
                        Group {
                            if let name = auth.name ?? auth.email, !name.isEmpty {
                                Text(DocHelpers.initials(name)).font(Theme.ui(13, weight: .semibold))
                            } else { Image(systemName: "person") }
                        }
                        .frame(width: 44, height: 44)
                        .background(Theme.paper, in: Circle())
                        .overlay(Circle().strokeBorder(Theme.cardBorder))
                    }.accessibilityLabel("Account")
                }
                Text("Schemes").font(Theme.title(34)).accessibilityAddTraits(.isHeader)
                HStack(spacing: 8) {
                    Image(systemName: "magnifyingglass").foregroundStyle(Theme.mute)
                    TextField("Search schemes, people, entities", text: $query)
                        .textInputAutocapitalization(.never).autocorrectionDisabled().font(Theme.ui(15.5))
                    if !query.isEmpty {
                        Button { query = "" } label: {
                            Image(systemName: "xmark.circle.fill").frame(width: 44, height: 44)
                        }.accessibilityLabel("Clear search")
                    }
                }
                .padding(.leading, 12).frame(minHeight: 44)
                .background(Theme.buttonSecondary, in: RoundedRectangle(cornerRadius: 12))
                if workspace.isImported {
                    StateMessage(title: "No schemes in this case", detail: "Your imported files are available in Evidence.")
                } else {
                    queue
                }
                meter
            }
            .padding(.horizontal, 16).padding(.vertical, 10)
        }
        .buttonStyle(.plain)
        .background(Theme.canvas)
        .foregroundStyle(Theme.ink)
        .scrollDismissesKeyboard(.interactively)
        .onChange(of: query) {
            if !workspace.isImported, needle.firstMatch(of: /\d{3,}/) != nil { store.ensureEntryIndex() }
        }
        .onChange(of: workspace.scopeKey) {
            query = ""
            closedLanes = []
            showCleared = false
        }
        .refreshable { if !workspace.isImported { store.refreshAll() } }
    }

    private var caseButton: some View {
        let title = workspace.isImported ? workspace.caseTitle : store.dataset.company
        let subtitle = workspace.isImported ? "New case · \(Format.plural(workspace.localFiles.count, "file"))"
            : store.dataset == .final ? "Final dataset · PBC locked" : "Practice dataset"
        return Button(action: onCases) {
            HStack(spacing: 10) {
                Text(String(title.prefix(1)).uppercased())
                    .font(Theme.ui(15, weight: .semibold)).frame(width: 30, height: 30)
                    .background(Theme.buttonSecondary, in: RoundedRectangle(cornerRadius: 8))
                VStack(alignment: .leading, spacing: 1) {
                    Text(title).font(Theme.ui(15, weight: .medium)).lineLimit(1)
                    Text(subtitle).font(Theme.ui(12)).foregroundStyle(Theme.mute)
                }
                Spacer()
                Image(systemName: "chevron.up.chevron.down").font(.caption).foregroundStyle(Theme.mute)
            }
            .padding(.leading, 6).padding(.trailing, 10).frame(minHeight: 44)
            .background(Theme.paper, in: RoundedRectangle(cornerRadius: 12))
            .overlay(RoundedRectangle(cornerRadius: 12).strokeBorder(Theme.cardBorder))
        }.accessibilityHint("Switch case or start a new case")
    }

    @ViewBuilder private var queue: some View {
        if let list = store.leads.value {
            let filtered = list.leads.filter(matches)
            let cleared = list.lookalikes.filter(matches)
            let drafts = Set(tray.drafts(for: store.dataset).map(\.leadId))
            let lanes = Dictionary(grouping: filtered) { lead in
                LeadRules.lane(lead, leadClaims: store.leadClaims[lead.leadId], standing: store.claims.claims,
                               inTray: drafts.contains(lead.leadId), reading: store.leadReadings[lead.leadId])
            }
            if let message = store.leads.errorMessage {
                Banner(tone: .warn, title: "Queue refresh failed", detail: message,
                       actionLabel: "Retry", action: store.refreshAll)
            }
            if store.entryIndex.building {
                Text("Indexing entries · \(store.entryIndex.done) of \(store.entryIndex.total)")
                    .font(Theme.ui(13)).foregroundStyle(Theme.ink3)
            }
            ForEach(QueueLane.allCases) { lane in
                if let rows = lanes[lane] { laneSection(lane, rows: rows) }
            }
            if filtered.isEmpty && cleared.isEmpty {
                Text(needle.isEmpty ? "No schemes in this dataset." : "No schemes match that search.")
                    .font(Theme.ui(15)).foregroundStyle(Theme.ink3).padding(.vertical)
            }
            if !cleared.isEmpty {
                Button { showCleared.toggle() } label: {
                    HStack {
                        Image(systemName: "checkmark.shield").foregroundStyle(Theme.ok)
                        Text("\(Format.plural(cleared.count, "look-alike")) cleared by records")
                        Spacer()
                        Image(systemName: showCleared ? "chevron.up" : "chevron.down")
                    }.font(Theme.ui(15)).foregroundStyle(Theme.ink2).frame(minHeight: 44)
                }
                if showCleared || !needle.isEmpty {
                    ForEach(cleared) { lead in
                        Button { select(lead) } label: {
                            VStack(alignment: .leading, spacing: 5) {
                                Text(lead.title).font(Theme.ui(15, weight: .medium))
                                if let reason = lead.clearedReason { Text(reason).font(Theme.ui(13)).foregroundStyle(Theme.ink2) }
                            }
                            .frame(maxWidth: .infinity, alignment: .leading).padding(12)
                            .overlay(RoundedRectangle(cornerRadius: 14).stroke(Theme.cardBorder, style: StrokeStyle(dash: [4,3])))
                        }
                    }
                }
            }
        } else if store.leads.isError {
            OfflinePanel(compact: true)
        } else { ProgressView("Loading schemes…").frame(maxWidth: .infinity, minHeight: 80) }
    }

    /// Keeps long lanes lazy, including the full Final dataset.
    private func laneSection(_ lane: QueueLane, rows: [LeadSummary]) -> some View {
        let open = !closedLanes.contains(lane)
        return VStack(spacing: 0) {
            Button {
                if open { closedLanes.insert(lane) } else { closedLanes.remove(lane) }
            } label: {
                HStack(spacing: 8) {
                    Circle().fill(lane.color).frame(width: 8, height: 8)
                    Text(lane.label).font(Theme.ui(15, weight: .medium))
                    Spacer()
                    Text("\(rows.count)").font(Theme.mono(13))
                    Image(systemName: open ? "chevron.down" : "chevron.right").font(.caption)
                }.padding(.horizontal, 4).foregroundStyle(Theme.ink2).frame(minHeight: 44)
            }.accessibilityValue(open ? "Expanded" : "Collapsed")
            if open {
                LazyVStack(spacing: 0) {
                    ForEach(rows) { lead in
                        Button { select(lead) } label: {
                            HStack(spacing: 9) {
                                VStack(alignment: .leading, spacing: 4) {
                                    Text(lead.title).font(Theme.ui(15, weight: .medium)).fixedSize(horizontal: false, vertical: true)
                                    ViewThatFits(in: .horizontal) {
                                        HStack(spacing: 6) { who(lead); Spacer(minLength: 4); amount(lead) }
                                        VStack(alignment: .leading) { who(lead); amount(lead) }
                                    }
                                }
                                Image(systemName: "chevron.right").font(.footnote).foregroundStyle(Theme.mute)
                            }
                            .frame(maxWidth: .infinity, minHeight: 48, alignment: .leading).padding(10)
                            .background(!ui.isCompact && lead.leadId == store.selectedLeadID ? Theme.selected : Theme.paper)
                            .contentShape(Rectangle())
                        }
                        if lead.id != rows.last?.id { Divider() }
                    }
                }
                .clipShape(RoundedRectangle(cornerRadius: 14))
                .overlay(RoundedRectangle(cornerRadius: 14).strokeBorder(Theme.cardBorder))
            }
        }
    }

    /// Names the documentary actor and the counterparty from the queue payload.
    private func who(_ lead: LeadSummary) -> some View {
        Text([lead.namedActor?.name, lead.entity.name].compactMap { $0 }.joined(separator: " · "))
            .font(Theme.ui(13)).foregroundStyle(Theme.mute).lineLimit(1)
    }

    /// Formats the scheme exposure using the same currency convention as its ledger.
    private func amount(_ lead: LeadSummary) -> some View {
        Text(Format.usd(lead.exposureAmount)).font(Theme.mono(13)).foregroundStyle(Theme.ink2)
            .fixedSize(horizontal: true, vertical: false)
    }

    /// Searches people and entities immediately, including indexed Entry numbers when available.
    private func matches(_ lead: LeadSummary) -> Bool {
        needle.isEmpty || LeadRules.searchText(lead, entryNumbers: store.entryIndex.byLead[lead.leadId]).contains(needle)
    }

    /// Loads the selected scheme and opens its detail on a compact display.
    private func select(_ lead: LeadSummary) {
        if lead.leadId != store.selectedLeadID { store.selectLead(lead.leadId) }
        ui.compactColumn = .content
    }

    private var meter: some View {
        let overview = store.overview.value
        let count = workspace.isImported ? 0 : overview?.usage?.meteredUnits
        return HStack(spacing: 6) {
            Circle().fill(count == nil || (!workspace.isImported && store.overview.isError) ? Theme.mute : Theme.ok)
                .frame(width: 6, height: 6)
            Text(count.map { "\(Format.plural($0, "PBC unit")) used" } ?? "PBC usage unavailable")
            if !workspace.isImported, let date = Format.parseISO(overview?.usageFetchedAt) {
                Text("· synced \(date, style: .relative) ago")
            }
        }.font(Theme.ui(12)).foregroundStyle(Theme.mute).padding(.vertical, 6)
    }
}

extension QueueLane {
    /// The accent used in queue and scheme headers.
    var color: Color {
        switch self {
        case .ready: Theme.roseInk
        case .review: Color(hex: 0xF0A93A)
        case .docs: Theme.mute
        case .sent: Theme.ink
        }
    }
}
