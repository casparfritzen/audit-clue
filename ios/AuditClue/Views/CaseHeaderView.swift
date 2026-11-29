// CaseHeaderView.swift
// Case proof header, ported from `frontend/src/components/CaseHeader.tsx`. It contrasts the
// grey ledger-only names with the actor that held documents name (or an honest unattributed
// label), shows a Blocked pill when a blocking check failed, the counterparty and exposure, an
// expandable detector-signals panel with `records/` paths, and any cleared-look-alike reason.

import SwiftUI

/// Proof header of one scheme.
struct CaseHeaderView: View {
    @Environment(WorkbenchStore.self) private var store
    let lead: LeadDetail
    let blockingCount: Int
    @State private var signalsOpen = false

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text(lead.title)
                .font(.system(size: 20, weight: .semibold))
                .foregroundStyle(Theme.ink)
                .fixedSize(horizontal: false, vertical: true)

            Text("\(lead.entity.name ?? "No counterparty") · \(Format.usd(lead.exposureAmount))")
                .font(.system(size: 14)).foregroundStyle(Theme.ink2)

            VStack(alignment: .leading, spacing: 6) {
                HStack(alignment: .firstTextBaseline, spacing: 6) {
                    SectionCaption(text: "Ledger only")
                    Text(ledgerNames).font(.system(size: 14)).foregroundStyle(Theme.ink3)
                }
                HStack(alignment: .firstTextBaseline, spacing: 6) {
                    Image(systemName: "arrow.turn.down.right").font(.system(size: 13)).foregroundStyle(Theme.ink3)
                        .accessibilityHidden(true)
                    actorView
                    if blockingCount > 0 {
                        StatusBadge(semantic: Semantic(tone: .bad, symbol: "xmark.octagon", label: "Blocked"))
                    }
                }
            }
            .padding(12)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(Theme.surfaceSubtle, in: RoundedRectangle(cornerRadius: 8))

            DisclosureGroup(isExpanded: $signalsOpen) {
                VStack(alignment: .leading, spacing: 10) {
                    ForEach(Array(lead.signals.enumerated()), id: \.offset) { _, signal in
                        VStack(alignment: .leading, spacing: 3) {
                            Text(Format.humanize(signal.code)).font(.system(size: 13, weight: .semibold))
                                .foregroundStyle(Theme.ink)
                            Text(signal.summary).font(.system(size: 13)).foregroundStyle(Theme.inkBody)
                                .fixedSize(horizontal: false, vertical: true)
                            if !signal.recordPaths.isEmpty {
                                Text(signal.recordPaths.joined(separator: "\n"))
                                    .font(Theme.mono(12)).foregroundStyle(Theme.ink3)
                                    .textSelection(.enabled)
                            }
                        }
                    }
                }
                .padding(.top, 6)
            } label: {
                Text(Format.plural(lead.signals.count, "signal"))
                    .font(.system(size: 14, weight: .medium)).foregroundStyle(Theme.ink2)
            }
            .disabled(lead.signals.isEmpty)

            if let reason = lead.clearedReason {
                Banner(tone: .mute, title: "Cleared look-alike", detail: reason)
            }
        }
        .onChange(of: lead.leadId) { signalsOpen = false }
    }

    private var ledgerNames: String {
        lead.ledgerActors.isEmpty
            ? "No ledger names"
            : lead.ledgerActors.map { actor in
                actor.employeeId.isEmpty ? actor.name : "\(actor.name) (#\(actor.employeeId))"
            }.joined(separator: ", ")
    }

    @ViewBuilder
    private var actorView: some View {
        if let actor = lead.namedActor {
            VStack(alignment: .leading, spacing: 2) {
                HStack(alignment: .firstTextBaseline, spacing: 6) {
                    Text(actor.name).font(.system(size: 21, weight: .bold)).foregroundStyle(Theme.ink)
                    Text("#\(actor.employeeId)").font(Theme.mono(14)).foregroundStyle(Theme.ink2)
                }
                if let title = actor.title {
                    Text([title, actor.department].compactMap { $0 }.joined(separator: " · "))
                        .font(.system(size: 13)).foregroundStyle(Theme.ink3)
                }
                Text("Named by held documents").font(.system(size: 12)).foregroundStyle(Theme.ink3)
            }
        } else {
            Text(unattributedLabel).font(.system(size: 16, weight: .medium)).foregroundStyle(Theme.ink2)
        }
    }

    private var unattributedLabel: String {
        let word = Semantics.actorWord(store.dataset)
        if lead.state == .lookalike { return "Cleared look-alike" }
        if lead.documents.isEmpty { return "No one \(word) yet — pull one Entry" }
        if store.readingUI == .loading { return "Reading documents…" }
        if lead.reading == nil { return "Not read yet" }
        return "No active actor \(word)"
    }
}
