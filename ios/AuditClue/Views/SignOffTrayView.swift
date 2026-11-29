// The sign-off tab contains the operator's local tray and Cortea's standing claims.
import SwiftUI

struct SignOffHomeView: View {
    @Environment(WorkbenchStore.self) private var store
    @Environment(TrayStore.self) private var tray
    @Environment(WorkbenchUIState.self) private var ui
    @Environment(EvidenceWorkspace.self) private var workspace
    @State private var checkedDraftID: String?
    @State private var checking = false

    private var drafts: [TrayDraft] { workspace.isImported ? [] : tray.drafts(for: store.dataset) }
    private var claimCount: String { workspace.isImported ? "0" : store.claims.claims.map { String($0.count) } ?? "—" }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            Text("Sign-off").font(Theme.title(34)).accessibilityAddTraits(.isHeader)
                .padding(.horizontal, 16).padding(.top, 14)
            HStack(spacing: 2) {
                segment("Tray · \(drafts.count) of \(Config.DraftLimits.maxDrafts)", claims: false)
                segment("Claims · \(claimCount)", claims: true)
            }
            .padding(3).background(Theme.buttonSecondary, in: RoundedRectangle(cornerRadius: 11))
            .padding(.horizontal, 16).padding(.vertical, 12)
            ScrollViewReader { proxy in
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 10) {
                        if let message = tray.storageError, !workspace.isImported {
                            Banner(tone: .warn, title: "Tray storage unavailable", detail: message)
                        }
                        if ui.showClaims {
                            if workspace.isImported { emptyClaims } else { StandingClaimsContent() }
                        } else {
                            if drafts.isEmpty {
                                StateMessage(title: "The tray is empty", detail: "Draft an accusation from a scheme and it waits here until you sign the batch.")
                            }
                            ForEach(drafts) { item in draftCard(item) }
                            if !workspace.isImported, let last = tray.batches[store.dataset] {
                                DisclosureGroup("Last receipts · \(last.receiptCount)") {
                                    if let notice = last.notice {
                                        Text(notice).font(Theme.ui(13)).foregroundStyle(Theme.warn)
                                    }
                                    ForEach(last.rows) { row in
                                        VStack(alignment: .leading, spacing: 4) {
                                            HStack {
                                                Text(row.name).font(Theme.ui(15))
                                                Spacer()
                                                StatusBadge(semantic: Semantics.receipt(row.resolution.outcome, dataset: store.dataset))
                                            }
                                            if let issue = row.resolution.issue {
                                                Text(issue).font(Theme.ui(13)).foregroundStyle(Theme.warn)
                                            }
                                        }.padding(.vertical, 5)
                                    }
                                    Text(last.receivedAt, format: .dateTime).font(Theme.ui(12)).foregroundStyle(Theme.mute)
                                }.font(Theme.ui(13)).padding(12)
                            }
                        }
                    }
                    .padding(.horizontal, 16)
                }
                .onChange(of: store.claims.claims, initial: true) { _, claims in
                    guard ui.showClaims, !workspace.isImported, let id = ui.claimToReveal,
                          claims?.contains(where: { $0.id == id }) == true else { return }
                    Task { @MainActor in
                        await Task.yield()
                        proxy.scrollTo(id, anchor: .center)
                        ui.claimToReveal = nil
                    }
                }
            }
            if !ui.showClaims { footer }
        }
        .foregroundStyle(Theme.ink).background(Theme.canvas)
        .task(id: "\(workspace.scopeKey):\(store.dataset.rawValue):\(ui.showClaims)") {
            checkedDraftID = nil
            if ui.showClaims && !workspace.isImported { await store.refreshClaims() }
        }
    }

    private var emptyClaims: some View {
        StateMessage(title: "No claims yet", detail: "Claims for this case appear here after sign-off.")
    }

    /// Selects the active tray or standing claims list.
    private func segment(_ title: String, claims: Bool) -> some View {
        Button { ui.showClaims = claims } label: {
            Text(title).font(Theme.ui(15, weight: ui.showClaims == claims ? .semibold : .regular))
                .frame(maxWidth: .infinity, minHeight: 44)
                .background(ui.showClaims == claims ? Theme.paper : .clear, in: RoundedRectangle(cornerRadius: 8))
        }.buttonStyle(.plain).accessibilityAddTraits(ui.showClaims == claims ? .isSelected : [])
    }

    /// Displays one local draft, its evidence counts and its latest confirmed outcome.
    private func draftCard(_ item: TrayDraft) -> some View {
        VStack(alignment: .leading, spacing: 5) {
            HStack(alignment: .top) {
                Button {
                    if store.selectedLeadID != item.leadId { store.selectLead(item.leadId) }
                    ui.workbenchTab = .schemes
                    ui.compactColumn = .content
                } label: {
                    VStack(alignment: .leading, spacing: 4) {
                        Text(item.draft.name).font(Theme.ui(17, weight: .semibold)) + Text("  #\(item.draft.employeeId)").font(Theme.mono(13)).foregroundColor(Theme.ink2)
                        Text(item.leadTitle).font(Theme.ui(15)).foregroundStyle(Theme.ink2)
                        if item.overridden.isEmpty {
                            Text("\(Format.plural(item.draft.transactionIds.count, "entry", "entries")) · \(Format.plural(item.draft.documentIds.count, "document"))")
                                .font(Theme.ui(13)).foregroundStyle(Theme.mute)
                        } else { Text("Overrides a failed check").font(Theme.ui(13)).foregroundStyle(Theme.bad) }
                    }
                    .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading).contentShape(Rectangle())
                }.buttonStyle(.plain).accessibilityHint("Open the scheme")
                if !item.requiresReconciliation && !store.accuseLocked {
                    Button { tray.remove(store.dataset, draftId: item.id) } label: {
                        Image(systemName: "xmark").foregroundStyle(Theme.mute).frame(width: 44, height: 44)
                    }.buttonStyle(.plain).accessibilityLabel("Remove \(item.draft.name) from tray")
                }
            }
            if let last = item.lastOutcome { StatusBadge(semantic: Semantics.receipt(last, dataset: store.dataset)) }
            if item.requiresReconciliation { reconciliation(item) }
        }
        .padding(12).background(Theme.paper, in: RoundedRectangle(cornerRadius: 14))
        .overlay(RoundedRectangle(cornerRadius: 14).strokeBorder(Theme.cardBorder))
    }

    /// Compares uncertain deliveries with a fresh standing-claims response before a retry.
    @ViewBuilder private func reconciliation(_ item: TrayDraft) -> some View {
        if checkedDraftID == item.id, store.claims.status == .ready, let claims = store.claims.claims {
            switch StandingClaimMatch.find(item.draft, in: claims) {
            case .absent:
                Text("No matching standing claim was found. Check the case before retrying.")
                    .font(Theme.ui(13)).foregroundStyle(Theme.warn)
                Button("Allow this draft to be retried") { tray.clearDeliveryWarning(store.dataset, draftIds: [item.id]) }
                    .buttonStyle(SecondaryButtonStyle())
            case .exact(let claim):
                Text(claim.accusationId).font(Theme.mono(13))
                Button("Remove reconciled draft") { tray.remove(store.dataset, draftId: item.id) }.buttonStyle(SecondaryButtonStyle())
            case .ambiguous:
                Text("Standing claims could not uniquely identify this draft. Review the cited entries and documents. Retry remains locked.")
                    .font(Theme.ui(13)).foregroundStyle(Theme.warn)
                Button("Check claims again") { checkedDraftID = nil }.buttonStyle(SecondaryButtonStyle())
            }
        } else {
            if case .failed(let reason) = store.claims.status { Text(reason).font(Theme.ui(13)).foregroundStyle(Theme.warn) }
            Button(checking ? "Checking claims…" : "Reconcile standing claims") {
                checking = true
                let scope = workspace.scopeKey
                Task {
                    await store.refreshClaims()
                    if workspace.scopeKey == scope { checkedDraftID = item.id }
                    checking = false
                }
            }.buttonStyle(SecondaryButtonStyle()).disabled(checking)
        }
    }

    private var footer: some View {
        let blocked = drafts.contains(where: \.requiresReconciliation)
        return ViewThatFits(in: .horizontal) {
            HStack(spacing: 10) { footerNote(blocked); sendButton(blocked) }
            VStack(alignment: .leading, spacing: 8) { footerNote(blocked); sendButton(blocked) }
        }
        .padding(.horizontal, 16).padding(.vertical, 10)
        .background(Theme.canvas).overlay(alignment: .top) { Divider() }
    }

    /// Explains the current batch requirement or write lock.
    private func footerNote(_ blocked: Bool) -> some View {
        Text(!workspace.isImported && store.accuseLocked ? "Accusations are locked on Final."
             : blocked ? "Reconcile unknown deliveries before sending." : "One SMS code signs the whole batch.")
            .font(Theme.ui(13)).foregroundStyle(Theme.ink2).frame(maxWidth: .infinity, alignment: .leading)
    }

    /// Freezes the active batch for the two-factor signing sheet.
    private func sendButton(_ blocked: Bool) -> some View {
        Button("Review and send") {
            guard !workspace.isImported, !store.accuseLocked, !drafts.isEmpty, !blocked else { return }
            ui.signOffDataset = store.dataset
            ui.signOffBatch = drafts
            ui.sheet = .signOff
        }
        .buttonStyle(.plain).font(Theme.ui(15, weight: .semibold))
        .padding(.horizontal, 15).frame(minHeight: 46)
        .foregroundStyle(drafts.isEmpty || blocked || store.accuseLocked ? Theme.mute : Theme.onInk)
        .background(drafts.isEmpty || blocked || store.accuseLocked ? Theme.buttonSecondary : Theme.roseInk,
                    in: RoundedRectangle(cornerRadius: 14))
        .disabled(drafts.isEmpty || blocked || store.accuseLocked || tray.storageError != nil)
    }
}

/// Compatibility presentation for an already-open tray sheet.
struct SignOffTrayView: View {
    @Environment(\.dismiss) private var dismiss
    var body: some View {
        NavigationStack { SignOffHomeView().toolbar { Button("Done") { dismiss() } } }
    }
}
