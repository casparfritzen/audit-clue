// ToastNoticeView.swift
// Bottom dark notice, ported from `frontend/src/components/ToastNotice.tsx`. Shows the latest
// PBC pull outcome (priority) or a local tray notice. A reconcile notice carries a
// `Refresh usage` action and stays until dismissed.

import SwiftUI

/// Floating notice at the bottom of the workbench.
struct ToastNoticeView: View {
    @Environment(WorkbenchStore.self) private var store

    var body: some View {
        if let content {
            HStack(alignment: .top, spacing: 10) {
                VStack(alignment: .leading, spacing: 3) {
                    Text(content.title).font(.system(size: 14, weight: .semibold))
                    Text(content.detail).font(.system(size: 13)).opacity(0.85)
                        .fixedSize(horizontal: false, vertical: true)
                    if let label = content.actionLabel {
                        Button(label) { store.refreshOverview() }
                            .font(.system(size: 13, weight: .semibold))
                            .underline()
                            .padding(.top, 2)
                    }
                }
                Spacer(minLength: 4)
                Button {
                    store.dismissNotice()
                } label: {
                    Image(systemName: "xmark").font(.system(size: 13, weight: .semibold)).frame(width: 32, height: 32)
                }
                .accessibilityLabel("Dismiss")
            }
            .foregroundStyle(.white)
            .padding(.leading, 14)
            .padding(.vertical, 10)
            .padding(.trailing, 6)
            .background(Theme.ink, in: RoundedRectangle(cornerRadius: 12))
            .frame(maxWidth: 560)
            .padding(.horizontal, 16)
            .padding(.bottom, 12)
            .transition(.move(edge: .bottom).combined(with: .opacity))
            .accessibilityElement(children: .contain)
        }
    }

    private var content: (title: String, detail: String, actionLabel: String?)? {
        if let notice = store.pullNotice {
            let extra = notice.unavailable.map { "\($0.reference): \($0.reason)" }.joined(separator: " · ")
            let detail = "\(notice.entryNumber) · \(notice.detail)" + (extra.isEmpty ? "" : " \(extra)")
            return (notice.title, detail, notice.needsReconcile ? "Refresh usage" : nil)
        }
        if let local = store.localNotice {
            return (local.title, local.detail, nil)
        }
        return nil
    }
}
