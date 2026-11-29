// StandingClaimsView.swift
// Standing claims sheet, ported from `frontend/src/components/StandingClaimsDrawer.tsx`: live
// read-only claims from `GET /api/datasets/{ds}/accusations` with status pills, match counts,
// submit time, the fetch timestamp, and a manual Refresh. On Final a recorded claim reads
// "Filed (pending)". There is no withdrawal action (the Cortea portal owns that).

import SwiftUI

/// Standing claims for the active dataset.
struct StandingClaimsView: View {
    @Environment(WorkbenchStore.self) private var store
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        let snapshot = store.claims
        NavigationStack {
            List {
                if case .failed(let message) = snapshot.status {
                    Banner(tone: .bad, title: "Refresh failed",
                           detail: "\(message).\(snapshot.claims != nil ? " Showing the last fetched list." : "")")
                        .listRowInsets(EdgeInsets())
                }
                if let claims = snapshot.claims {
                    if claims.isEmpty {
                        Text("No standing claims on this dataset.").font(.system(size: 15)).foregroundStyle(Theme.ink3)
                    } else {
                        ForEach(claims) { claim in
                            claimRow(claim)
                        }
                    }
                } else if snapshot.status == .loading {
                    HStack(spacing: 8) {
                        ProgressView().controlSize(.small)
                        Text("Loading standing claims…").font(.system(size: 15)).foregroundStyle(Theme.ink3)
                    }
                } else if snapshot.status == .idle {
                    Text("Standing claims unavailable. Use Refresh to check Cortea.")
                        .font(.system(size: 15)).foregroundStyle(Theme.ink3)
                }
            }
            .navigationTitle("Standing claims")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Done") { dismiss() } }
                ToolbarItem(placement: .primaryAction) {
                    Button(snapshot.status == .loading ? "Refreshing…" : "Refresh") {
                        Task { await store.refreshClaims() }
                    }
                    .disabled(snapshot.status == .loading)
                }
                ToolbarItem(placement: .bottomBar) {
                    Text("\(store.dataset.label) · " + (snapshot.fetchedAt.map { "fetched \(Format.clockSeconds($0))" } ?? "not fetched yet"))
                        .font(.system(size: 13)).foregroundStyle(Theme.ink3)
                }
            }
            .refreshable { await store.refreshClaims() }
        }
    }

    private func claimRow(_ claim: Claim) -> some View {
        VStack(alignment: .leading, spacing: 5) {
            HStack(alignment: .firstTextBaseline, spacing: 6) {
                Text(claim.name).font(.system(size: 16, weight: .semibold)).foregroundStyle(Theme.ink)
                Text("#\(claim.employeeId)").font(Theme.mono(13)).foregroundStyle(Theme.ink2)
                Spacer()
                StatusBadge(semantic: Semantics.claim(claim.status, dataset: store.dataset))
            }
            Text("\(Format.plural(claim.transactionIds.count, "entry", "entries")) · \(claim.entriesMatched.map(String.init) ?? "—") matched · sent \(Format.clock(claim.submittedAt))")
                .font(.system(size: 13)).foregroundStyle(Theme.ink2)
            Text(claim.accusationId).font(Theme.mono(12)).foregroundStyle(Theme.ink3).textSelection(.enabled)
        }
        .padding(.vertical, 4)
        .accessibilityElement(children: .combine)
    }
}
