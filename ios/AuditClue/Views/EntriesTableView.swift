// Entry cards expose each metered action and link to the read-only ClickHouse journal lines.
import SwiftUI

struct EntriesTableView: View {
    @Environment(WorkbenchStore.self) private var store
    @Environment(WorkbenchUIState.self) private var ui
    let lead: LeadDetail
    @State private var openEntry: LeadEntry?

    var body: some View {
        let ordered = lead.entries.filter(\.diagnostic) + lead.entries.filter { !$0.diagnostic }
        LazyVStack(alignment: .leading, spacing: 10) {
            HStack {
                Text("\(Format.plural(ordered.count, "entry", "entries")) · \(ordered.filter { $0.pull == .held }.count) held")
                Spacer()
                if store.pbcLocked { Label("PBC locked", systemImage: "lock.fill") }
            }.font(Theme.ui(13)).foregroundStyle(Theme.mute)
            if ordered.isEmpty { StateMessage(title: "No entries", detail: "No Entry numbers were returned for this scheme.") }
            ForEach(ordered) { entry in entryCard(entry) }
        }
        .padding(16)
        .sheet(item: $openEntry) { entry in
            NavigationStack {
                ScrollView {
                    VStack(alignment: .leading, spacing: 14) {
                        Text(Format.usd(entry.amount)).font(Theme.mono(22, weight: .bold))
                        Text(entry.memo).font(Theme.ui(16))
                        Text([entry.postingDate, entry.source, entry.documentNumber].filter { !$0.isEmpty }.joined(separator: " · "))
                            .font(Theme.mono(13)).foregroundStyle(Theme.mute)
                        EntryDrilldownView(entryNumber: entry.entryNumber)
                        LabeledContent("Preparer", value: entry.preparer)
                        LabeledContent("Approver", value: entry.approver)
                    }.frame(maxWidth: .infinity, alignment: .leading).padding(16)
                }
                .navigationTitle(entry.entryNumber).navigationBarTitleDisplayMode(.inline)
                .toolbar { Button("Done") { openEntry = nil } }
            }.presentationDetents([.medium, .large]).presentationDragIndicator(.visible)
        }
        .onAppear(perform: openRequestedEntry).onChange(of: ui.openEntry) { openRequestedEntry() }
    }

    /// Opens the matching journal entry when an exhibit links to it.
    private func openRequestedEntry() {
        if let requested = ui.openEntry {
            openEntry = lead.entries.first { $0.entryNumber == requested }
            ui.openEntry = nil
        }
    }

    /// Presents the memo, source, exposure, and the current pull state.
    private func entryCard(_ entry: LeadEntry) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Button { openEntry = entry } label: {
                VStack(alignment: .leading, spacing: 5) {
                    ViewThatFits(in: .horizontal) {
                        HStack { number(entry); Spacer(); amount(entry) }
                        VStack(alignment: .leading) { number(entry); amount(entry) }
                    }
                    if !entry.memo.isEmpty { Text(entry.memo).font(Theme.ui(15)).foregroundStyle(Theme.inkBody) }
                    Text([entry.postingDate, entry.source].filter { !$0.isEmpty }.joined(separator: " · "))
                        .font(Theme.ui(13)).foregroundStyle(Theme.mute)
                }.frame(maxWidth: .infinity, minHeight: 44, alignment: .leading).contentShape(Rectangle())
            }.buttonStyle(.plain).accessibilityHint("Opens the journal lines")
            HStack(spacing: 6) {
                let status = entry.pull == .held
                    ? Semantic(tone: .ok, symbol: "checkmark.circle", label: "Documents held") : Semantics.pull(entry.pull)
                StatusBadge(semantic: status)
                Spacer()
                pullAction(entry)
            }
        }.padding(12)
            .background(Theme.paper, in: RoundedRectangle(cornerRadius: 14))
            .overlay(RoundedRectangle(cornerRadius: 14).strokeBorder(Theme.cardBorder))
    }

    /// Identifies diagnostic entries beside their ledger number.
    private func number(_ entry: LeadEntry) -> some View {
        HStack(spacing: 6) {
            Text(entry.entryNumber).font(Theme.mono(13, weight: .semibold))
            if entry.diagnostic {
                Text("Diagnostic").font(Theme.ui(12, weight: .semibold)).foregroundStyle(Theme.roseInk)
                    .padding(.horizontal, 6).padding(.vertical, 3).background(Theme.roseRow, in: Capsule())
            }
        }
    }

    /// Displays the entry amount with monospaced figures.
    private func amount(_ entry: LeadEntry) -> some View {
        Text(Format.usd(entry.amount)).font(Theme.mono(13))
    }

    /// Selects the metered pull, free replay or read-only state for this entry.
    @ViewBuilder private func pullAction(_ entry: LeadEntry) -> some View {
        if store.pbcLocked {
            Label("PBC locked", systemImage: "lock.fill").font(Theme.ui(13)).foregroundStyle(Theme.mute)
        } else if store.pendingPull == entry.entryNumber {
            HStack { ProgressView().controlSize(.small); Text("Pulling…") }.font(Theme.ui(13)).frame(minHeight: 44)
        } else if entry.pull == .noEvidence {
            Text("Nothing to pull").font(Theme.ui(13)).foregroundStyle(Theme.mute)
        } else if entry.pull == .unknown {
            Text("Pull status unknown").font(Theme.ui(13)).foregroundStyle(Theme.mute)
        } else {
            let label = entry.pull == .held ? "Replay · free" : entry.pull == .unavailable ? "Retry · 1 unit" : "Pull · 1 unit"
            let button = Button(label) { store.pullEntry(entry.entryNumber) }
                .disabled(store.pendingPull != nil || store.pullNotice?.needsReconcile == true)
            if entry.diagnostic && entry.pull != .held { button.buttonStyle(PrimaryButtonStyle()) }
            else { button.buttonStyle(SecondaryButtonStyle()) }
        }
    }
}
