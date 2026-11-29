// OfflinePanel.swift
// Honest backend-offline panel, ported from `frontend/src/components/OfflinePanel.tsx`.
// Shown when a boot call (`/api/health`, `/overview`, `/leads`) failed and nothing was loaded.
// It lists each call's live status and the backend URL, and never shows cached or guessed values.

import SwiftUI

/// Offline notice with per-endpoint status, retry, and a path to Settings.
struct OfflinePanel: View {
    @Environment(WorkbenchStore.self) private var store
    @Environment(WorkbenchUIState.self) private var ui
    /// Compact layout for the queue column.
    var compact = false

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("Backend offline")
                .font(.system(size: compact ? 17 : 22, weight: .semibold))
                .foregroundStyle(Theme.ink)
            Text("Audit Clue could not reach the API for \(store.dataset.label), so nothing is shown. No values are guessed or cached in their place.")
                .font(.system(size: 14)).foregroundStyle(Theme.inkBody)
                .fixedSize(horizontal: false, vertical: true)
            Text(store.backendURL)
                .font(Theme.mono(13)).foregroundStyle(Theme.ink2)
                .textSelection(.enabled)

            VStack(alignment: .leading, spacing: 6) {
                ForEach(store.bootCalls, id: \.path) { call in
                    HStack(alignment: .firstTextBaseline, spacing: 8) {
                        Text("GET \(call.path)").font(Theme.mono(12)).foregroundStyle(Theme.inkBody)
                            .lineLimit(2)
                        Spacer(minLength: 6)
                        Text(statusLabel(call))
                            .font(.system(size: 12, weight: .medium))
                            .foregroundStyle(statusColor(call))
                            .multilineTextAlignment(.trailing)
                    }
                }
            }
            .padding(10)
            .background(Theme.surfaceSubtle, in: RoundedRectangle(cornerRadius: 8))

            HStack(spacing: 10) {
                Button(retrying ? "Retrying…" : "Retry connection") { store.refreshAll() }
                    .buttonStyle(PrimaryButtonStyle())
                    .disabled(retrying)
                Button("Backend URL") { ui.sheet = .settings }
                    .buttonStyle(SecondaryButtonStyle())
            }
            Text("Health is polled every \(Config.healthPollSeconds) seconds.")
                .font(.system(size: 12)).foregroundStyle(Theme.ink3)
        }
        .padding(compact ? 4 : 28)
        .frame(maxWidth: 560, alignment: .leading)
        .accessibilityElement(children: .contain)
    }

    private var retrying: Bool { store.bootCalls.contains { $0.loading } }

    private func statusLabel(_ call: (path: String, failed: Bool, loading: Bool, settled: Bool, error: String?, hasValue: Bool)) -> String {
        if call.loading { return "Trying…" }
        if call.failed { return call.error ?? "Failed" }
        if call.settled { return "OK" }
        return "Not tried"
    }

    private func statusColor(_ call: (path: String, failed: Bool, loading: Bool, settled: Bool, error: String?, hasValue: Bool)) -> Color {
        if call.loading { return Theme.ink3 }
        if call.failed { return Theme.bad }
        return call.settled ? Theme.ok : Theme.ink3
    }
}
