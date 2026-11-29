// EntriesTableView.swift
// Entries tab, ported from `frontend/src/components/EntriesTable.tsx`: diagnostic entries first,
// inline ClickHouse drill-down per Entry, and metered single-entry PBC pulls
// (`Pull · 1 unit`, `Replay · free` when held, `PBC locked` on locked Final).
// Preparer and approver stay muted ledger metadata, never styled as findings.

import SwiftUI

/// Entry list of one scheme.
struct EntriesTableView: View {
    @Environment(WorkbenchStore.self) private var store
    @Environment(WorkbenchUIState.self) private var ui
    let lead: LeadDetail
    @State private var openKeys: Set<String> = []

    var body: some View {
        let ordered = lead.entries.filter(\.diagnostic) + lead.entries.filter { !$0.diagnostic }
        let held = lead.entries.filter { $0.pull == .held }.count
        VStack(alignment: .leading, spacing: 0) {
            VStack(alignment: .leading, spacing: 4) {
                Text("\(Format.plural(lead.entries.count, "entry", "entries")) · \(held) held")
                    .font(.system(size: 14, weight: .medium)).foregroundStyle(Theme.ink)
                if let pending = store.pendingPull {
                    Label("Pulling \(pending)…", systemImage: "hourglass").font(.system(size: 13)).foregroundStyle(Theme.warn)
                } else if store.pbcLocked {
                    Label("PBC locked on Final", systemImage: "lock.fill").font(.system(size: 13)).foregroundStyle(Theme.warn)
                }
            }
            .padding(16)

            if ordered.isEmpty {
                StateMessage(title: "No entries", detail: "The server listed no Entry numbers for this scheme.")
            } else {
                ForEach(ordered) { entry in
                    EntryRow(entry: entry, open: openKeys.contains(key(entry.entryNumber))) {
                        toggle(entry.entryNumber)
                    }
                    .id("entry-\(entry.entryNumber)")
                    Divider()
                }
            }
        }
        .onAppear(perform: openRequestedEntry)
        .onChange(of: ui.openEntry) { openRequestedEntry() }
    }

    private func key(_ entryNumber: String) -> String { "\(store.dataset.rawValue):\(entryNumber)" }

    private func toggle(_ entryNumber: String) {
        let key = key(entryNumber)
        if openKeys.contains(key) { openKeys.remove(key) } else { openKeys.insert(key) }
    }

    private func openRequestedEntry() {
        if let entry = ui.openEntry { openKeys.insert(key(entry)) }
    }
}

/// One Entry with its pull action and optional drill-down.
private struct EntryRow: View {
    @Environment(WorkbenchStore.self) private var store
    let entry: LeadEntry
    let open: Bool
    let onToggle: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Button(action: onToggle) {
                    HStack(spacing: 6) {
                        Image(systemName: open ? "chevron.down" : "chevron.right")
                            .font(.system(size: 12, weight: .semibold)).foregroundStyle(Theme.ink3)
                        Text(entry.entryNumber).font(Theme.mono(14, weight: .semibold)).foregroundStyle(Theme.ink)
                            .fixedSize()
                    }
                    .frame(minHeight: 36)
                }
                .buttonStyle(.plain)
                .accessibilityLabel("Entry \(entry.entryNumber)")
                .accessibilityHint(open ? "Hides ledger lines" : "Shows ledger lines from ClickHouse")
                if entry.diagnostic {
                    Text("Diagnostic entry").font(.system(size: 12, weight: .medium)).foregroundStyle(Theme.roseInk)
                        .padding(.horizontal, 6).padding(.vertical, 2)
                        .background(Theme.roseRow, in: RoundedRectangle(cornerRadius: 4))
                }
                Spacer()
                Text(Format.usd(entry.amount)).font(Theme.mono(14)).foregroundStyle(Theme.ink)
            }

            Text(entry.memo).font(.system(size: 14)).foregroundStyle(Theme.inkBody)
                .fixedSize(horizontal: false, vertical: true)
            Text([entry.postingDate, entry.source, entry.documentNumber].filter { !$0.isEmpty }.joined(separator: " · "))
                .font(Theme.mono(12)).foregroundStyle(Theme.ink3)
            HStack(spacing: 4) {
                SectionCaption(text: "Ledger")
                Text(people).font(.system(size: 13)).foregroundStyle(Theme.ink3)
            }

            HStack(spacing: 8) {
                if entry.pull == .held {
                    StatusBadge(semantic: Semantic(tone: .ok, symbol: "checkmark.circle",
                                                   label: "\(entry.documentIds.count) held"))
                } else {
                    StatusBadge(semantic: Semantics.pull(entry.pull))
                }
                Spacer()
                action
            }
            if open {
                EntryDrilldownView(entryNumber: entry.entryNumber)
            }
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 12)
        .background(entry.diagnostic ? Theme.surfaceSubtle : Theme.paper)
    }

    private var people: String {
        let names = [entry.preparer, entry.approver].filter { !$0.isEmpty }
        return names.isEmpty ? "—" : names.joined(separator: ", ")
    }

    @ViewBuilder
    private var action: some View {
        let pulling = store.pendingPull == entry.entryNumber
        let busy = store.pendingPull != nil
        switch entry.pull {
        case .held:
            Button(pulling ? "Replaying…" : "Replay · free") { store.pullEntry(entry.entryNumber) }
                .buttonStyle(SecondaryButtonStyle())
                .disabled(busy)
        case .noEvidence:
            Text("Nothing to pull").font(.system(size: 13)).foregroundStyle(Theme.ink3)
        default:
            if store.pbcLocked {
                Label("PBC locked", systemImage: "lock.fill").font(.system(size: 13)).foregroundStyle(Theme.warn)
            } else {
                let label = pulling ? "Pulling…" : (entry.pull == .unavailable ? "Retry · 1 unit" : "Pull · 1 unit")
                if entry.diagnostic {
                    Button(label) { store.pullEntry(entry.entryNumber) }
                        .buttonStyle(PrimaryButtonStyle())
                        .disabled(busy)
                } else {
                    Button(label) { store.pullEntry(entry.entryNumber) }
                        .buttonStyle(SecondaryButtonStyle())
                        .disabled(busy)
                }
            }
        }
    }
}
