// WorkbenchView.swift
// Root layout, ported from `frontend/src/App.tsx`. A three-column `NavigationSplitView`:
// scheme queue | case stage (header, checks or entries) | exhibit viewer. On iPad the columns
// sit side by side like the web two-pane workbench; on iPhone they collapse to a stack that
// starts at the queue. Sheets: sign-off tray, standing claims, draft composer, 3-step sign-off,
// settings. The toast overlays the bottom edge.

import SwiftUI

/// Root workbench screen.
struct WorkbenchView: View {
    @Environment(WorkbenchStore.self) private var store
    @Environment(TrayStore.self) private var tray
    @Environment(WorkbenchUIState.self) private var ui
    @Environment(AuthService.self) private var auth
    @State private var columns: NavigationSplitViewVisibility = .all
    @Environment(\.horizontalSizeClass) private var sizeClass

    var body: some View {
        @Bindable var ui = ui
        NavigationSplitView(columnVisibility: $columns, preferredCompactColumn: $ui.compactColumn) {
            SchemeQueueView()
                .navigationSplitViewColumnWidth(min: 280, ideal: 320, max: 380)
        } content: {
            CaseStageView()
                .navigationSplitViewColumnWidth(min: 380, ideal: 520, max: 720)
        } detail: {
            DocumentViewerView()
        }
        .navigationSplitViewStyle(.balanced)
        .background(Theme.canvas)
        .overlay(alignment: .bottom) { ToastNoticeView() }
        .sheet(item: $ui.sheet) { sheet in
            sheetContent(sheet)
                .environment(store)
                .environment(tray)
                .environment(ui)
                .environment(auth)
                .preferredColorScheme(.light)
                .tint(Theme.ink)
        }
        .onChange(of: sizeClass, initial: true) { _, value in ui.isCompact = value == .compact }
        .onChange(of: store.selectedLeadID) { ui.resetJumps() }
        .onChange(of: store.dataset) { ui.resetJumps() }
    }

    @ViewBuilder
    private func sheetContent(_ sheet: ActiveSheet) -> some View {
        switch sheet {
        case .tray: SignOffTrayView()
        case .claims: StandingClaimsView()
        case .draft: DraftComposerView()
        case .signOff: SignOffModalView(dataset: ui.signOffDataset, batch: ui.signOffBatch)
        case .settings: SettingsSheet()
        }
    }
}
