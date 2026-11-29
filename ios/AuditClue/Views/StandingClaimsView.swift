// Displays the latest standing claims and their status directly from the active dataset.
import SwiftUI

struct StandingClaimsContent: View {
    @Environment(WorkbenchStore.self) private var store

    var body: some View {
        let snapshot = store.claims
        VStack(alignment: .leading, spacing: 10) {
            if case .failed(let message) = snapshot.status {
                Banner(tone: .warn, title: "Claims refresh failed",
                       detail: snapshot.claims == nil ? message : "\(message) Showing the last fetched list.")
            }
            if let claims = snapshot.claims {
                if claims.isEmpty {
                    StateMessage(title: "No claims yet", detail: "Claims appear here after sign-off.")
                }
                ForEach(claims) { claim in
                    VStack(alignment: .leading, spacing: 6) {
                        HStack(alignment: .firstTextBaseline) {
                            Text(claim.name).font(Theme.ui(17, weight: .semibold))
                            Spacer()
                            StatusBadge(semantic: Semantics.claim(claim.status, dataset: store.dataset))
                        }
                        Text("#\(claim.employeeId)").font(Theme.mono(13))
                        Text("\(Format.plural(claim.transactionIds.count, "entry", "entries")) · \(claim.entriesMatched.map(String.init) ?? "—") matched · sent \(Format.dateTime(claim.submittedAt))")
                            .font(Theme.ui(13)).foregroundStyle(Theme.ink2)
                        Text(claim.accusationId).font(Theme.mono(12)).foregroundStyle(Theme.mute).textSelection(.enabled)
                    }
                    .padding(12).background(Theme.paper, in: RoundedRectangle(cornerRadius: 14))
                    .overlay(RoundedRectangle(cornerRadius: 14).strokeBorder(Theme.cardBorder))
                    .accessibilityElement(children: .combine).id(claim.id)
                }
            } else if snapshot.status == .loading {
                ProgressView("Loading claims…").frame(minHeight: 44)
            }
            HStack {
                if let at = snapshot.fetchedAt { Text("Fetched \(Format.clockSeconds(at))").font(Theme.ui(12)).foregroundStyle(Theme.mute) }
                Spacer()
                Button("Refresh") { Task { await store.refreshClaims() } }
                    .disabled(snapshot.status == .loading).frame(minHeight: 44)
            }
        }
    }
}

struct StandingClaimsView: View {
    @Environment(EvidenceWorkspace.self) private var workspace
    @Environment(WorkbenchStore.self) private var store
    @Environment(\.dismiss) private var dismiss
    var body: some View {
        NavigationStack {
            ScrollView {
                if workspace.isImported { StateMessage(title: "No claims yet", detail: nil) }
                else { StandingClaimsContent().padding(16) }
            }
            .task { if !workspace.isImported { await store.refreshClaims() } }
            .navigationTitle("Claims").navigationBarTitleDisplayMode(.inline)
            .toolbar { Button("Done") { dismiss() } }
        }
    }
}
