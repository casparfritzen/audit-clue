// SignOffTrayView.swift
// Sign-off tray sheet, ported from `frontend/src/components/SignOffTray.tsx`: 0..10 locally
// queued drafts for the active dataset, overrides and last attempt per draft, the summary of the
// latest server receipt batch, and `Review and send` into the 3-step 2FA sign-off. Disabled when
// Final accusations are locked by the server.

import SwiftUI

/// Sign-off tray for the active dataset.
struct SignOffTrayView: View {
    @Environment(WorkbenchStore.self) private var store
    @Environment(TrayStore.self) private var tray
    @Environment(WorkbenchUIState.self) private var ui
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        let drafts = tray.drafts(for: store.dataset)
        NavigationStack {
            List {
                if drafts.isEmpty {
                    Text("Nothing queued. Open a scheme where the documents \(Semantics.actorWord(store.dataset) == "proven" ? "prove" : "name") an actor, then use Draft accusation.")
                        .font(.system(size: 15)).foregroundStyle(Theme.ink3)
                } else {
                    Section("\(store.dataset.label) · \(drafts.count) of \(Config.DraftLimits.maxDrafts)") {
                        ForEach(drafts) { item in
                            draftRow(item)
                        }
                    }
                }
                if let batch = tray.batches[store.dataset] {
                    Section("Last receipts") {
                        Text("\(batch.receivedAt.formatted(date: .omitted, time: .shortened)) — \(summary(batch))")
                            .font(.system(size: 14)).foregroundStyle(Theme.inkBody)
                    }
                }
                Section {
                    if store.accuseLocked {
                        Label("Accusations locked on Final (ALLOW_SUBMIT_ACCUSATION is off).", systemImage: "lock.fill")
                            .font(.system(size: 14)).foregroundStyle(Theme.warn)
                    } else {
                        Text("One SMS code signs the whole batch.").font(.system(size: 14)).foregroundStyle(Theme.ink3)
                    }
                    Button("Review and send") {
                        ui.signOffDataset = store.dataset
                        ui.signOffBatch = drafts
                        ui.sheet = .signOff
                    }
                    .buttonStyle(PrimaryButtonStyle())
                    .disabled(drafts.isEmpty || store.accuseLocked)
                    .listRowBackground(Color.clear)
                }
            }
            .navigationTitle("Sign-off tray")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) { Button("Done") { dismiss() } }
            }
        }
    }

    private func draftRow(_ item: TrayDraft) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack(alignment: .firstTextBaseline, spacing: 6) {
                Text(item.draft.name).font(.system(size: 16, weight: .semibold)).foregroundStyle(Theme.ink)
                Text("#\(item.draft.employeeId)").font(Theme.mono(13)).foregroundStyle(Theme.ink2)
                Spacer()
                Button("Remove", role: .destructive) { tray.remove(store.dataset, draftId: item.id) }
                    .font(.system(size: 14))
                    .buttonStyle(.borderless)
                    .accessibilityLabel("Remove \(item.draft.name)")
            }
            Text(item.leadTitle).font(.system(size: 13)).foregroundStyle(Theme.ink2)
            Text("\(Format.plural(item.draft.transactionIds.count, "entry", "entries")) · \(Format.plural(item.draft.documentIds.count, "document"))")
                .font(.system(size: 13)).foregroundStyle(Theme.ink3)
            if !item.overridden.isEmpty {
                Text("Overrides a failed check (\(item.overridden.joined(separator: ", ")))")
                    .font(.system(size: 13)).foregroundStyle(Theme.bad)
            }
            if let outcome = item.lastOutcome {
                let semantic = Semantics.receipt(outcome, dataset: store.dataset)
                HStack(spacing: 6) {
                    Text("Last attempt:").font(.system(size: 13)).foregroundStyle(Theme.ink3)
                    StatusBadge(semantic: semantic)
                }
                if outcome == .deliveryUnknown {
                    Text("Reconcile standing claims before any resend.").font(.system(size: 13)).foregroundStyle(Theme.warn)
                }
            }
        }
        .padding(.vertical, 4)
    }

    private func summary(_ batch: ReceiptBatch) -> String {
        let order: [ReceiptOutcome] = [.correct, .wrong, .recorded, .rejected, .deliveryUnknown, .notSent, .unknown]
        let parts = order.compactMap { outcome -> String? in
            let count = batch.receipts.filter { $0.outcome == outcome }.count
            return count > 0 ? "\(count) \(Semantics.receipt(outcome, dataset: store.dataset).label.lowercased())" : nil
        }
        return parts.isEmpty ? "0 receipts" : parts.joined(separator: ", ")
    }
}
