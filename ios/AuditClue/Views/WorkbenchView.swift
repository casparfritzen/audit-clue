// Adaptive native navigation. A phone pushes one detail above its three-tab list. A sufficiently
// wide iPad keeps the same list and tab bar in a 372-point pane beside the selected detail.
import SwiftUI

struct WorkbenchView: View {
    @Environment(WorkbenchStore.self) private var store
    @Environment(TrayStore.self) private var tray
    @Environment(WorkbenchUIState.self) private var ui
    @Environment(AuthService.self) private var auth
    @Environment(\.horizontalSizeClass) private var sizeClass
    @State private var workspace: EvidenceWorkspace
    @State private var containerSize: CGSize = .zero
    @State private var pickingCase = false
    @State private var pendingNewCase = false
    @State private var creatingCase = false
    @AccessibilityFocusState private var focusedTab: WorkbenchTab?

    /// A signed-in session retains the workspace across locks. Previews can construct an empty one.
    init(workspace: EvidenceWorkspace = EvidenceWorkspace()) {
        _workspace = State(initialValue: workspace)
    }

    var body: some View {
        @Bindable var ui = ui
        GeometryReader { frame in
            // 372 points for the list plus at least 300 each for checks and exhibits.
            let wide = sizeClass != .compact && frame.size.width >= 973 && UIDevice.current.userInterfaceIdiom == .pad
            Group {
                if wide {
                    HStack(spacing: 0) {
                        sidebar.frame(width: 372)
                        Rectangle().fill(Theme.line).frame(width: 1)
                        NavigationStack { detail }
                            .frame(maxWidth: .infinity)
                    }
                } else {
                    NavigationStack {
                        sidebar.toolbar(.hidden, for: .navigationBar)
                            .navigationDestination(isPresented: compactDetail) {
                                detail.navigationBarBackButtonHidden()
                            }
                    }
                }
            }
            .onChange(of: wide, initial: true) { _, wide in ui.isCompact = !wide }
        }
        .onGeometryChange(for: CGSize.self) { $0.size } action: { containerSize = $0 }
        .background(Theme.canvas.ignoresSafeArea())
        .foregroundStyle(Theme.ink)
        .overlay(alignment: .top) {
            if !workspace.isImported {
                ToastNoticeView()
                    .animation(.easeOut(duration: 0.25), value: store.pullNotice)
                    .animation(.easeOut(duration: 0.25), value: store.localNotice)
            }
        }
        .sheet(item: $ui.sheet) { sheet in
            sheetContent(sheet)
                .modifier(WorkbenchSheetStyle(containerSize: containerSize, short: sheet == .settings))
        }
        .sheet(isPresented: $pickingCase, onDismiss: {
            if pendingNewCase {
                pendingNewCase = false
                creatingCase = true
            }
        }) {
            CasePickerView {
                pendingNewCase = true
                pickingCase = false
            }.modifier(WorkbenchSheetStyle(containerSize: containerSize, short: true))
        }
        .fullScreenCover(isPresented: $creatingCase) { NewCaseFlowView() }
        .environment(workspace)
        .onChange(of: store.selectedLeadID) { ui.resetJumps() }
        .onChange(of: store.backendURL) { _, _ in
            workspace.backendChanged()
            resetNavigation()
        }
        .onChange(of: workspace.scopeKey) { resetNavigation() }
        .task {
            await Task.yield()
            if UIAccessibility.isVoiceOverRunning {
                if ui.compactColumn == .sidebar { focusedTab = ui.workbenchTab }
                else { UIAccessibility.post(notification: .screenChanged, argument: nil) }
            }
        }
    }

    /// Closes downstream surfaces and frozen batches when their dataset or origin changes.
    private func resetNavigation() {
        ui.resetJumps()
        ui.compactColumn = .sidebar
        ui.workbenchTab = .schemes
        ui.showClaims = false
        ui.sheet = nil
        ui.signOffBatch = []
        ui.tabByKey.removeAll()
        ui.docByKey.removeAll()
    }

    private var compactDetail: Binding<Bool> {
        Binding(get: { ui.workbenchTab != .signOff && ui.compactColumn != .sidebar },
                set: { shown in if !shown { ui.compactColumn = .sidebar } })
    }

    private var sidebar: some View {
        VStack(spacing: 0) {
            Group {
                switch ui.workbenchTab {
                case .schemes:
                    SchemeQueueView(onCases: { pickingCase = true }, onAccount: { ui.sheet = .settings })
                case .evidence: EvidenceLibraryView()
                case .signOff: SignOffHomeView()
                }
            }.frame(maxWidth: .infinity, maxHeight: .infinity)
            HStack(spacing: 0) {
                tabButton(.schemes, title: "Schemes", symbol: "checklist")
                tabButton(.evidence, title: "Evidence", symbol: "folder")
                tabButton(.signOff, title: "Sign-off", symbol: "paperplane")
            }
            .padding(.horizontal, 8).padding(.top, 6)
            .background(Theme.paper.ignoresSafeArea(edges: .bottom))
            .overlay(alignment: .top) { Rectangle().fill(Theme.line).frame(height: 1) }
        }
        .background(Theme.canvas)
    }

    /// Keeps the tray badge bound to the currently selected case.
    private func tabButton(_ tab: WorkbenchTab, title: String, symbol: String) -> some View {
        let active = ui.workbenchTab == tab
        let count = tab == .signOff && !workspace.isImported ? tray.drafts(for: store.dataset).count : 0
        return Button {
            ui.compactColumn = .sidebar
            ui.workbenchTab = tab
        } label: {
            VStack(spacing: 3) {
                Image(systemName: symbol).font(.system(size: 20))
                    .overlay(alignment: .topTrailing) {
                        if count > 0 {
                            Text("\(count)").font(Theme.ui(11, weight: .semibold)).foregroundStyle(Theme.onInk)
                                .padding(.horizontal, 5).frame(minWidth: 18, minHeight: 18)
                                .background(Theme.roseInk, in: .capsule).offset(x: 13, y: -7)
                        }
                    }
                Text(title).font(Theme.ui(11, weight: .medium))
            }
            .foregroundStyle(active ? Theme.ink : Theme.mute)
            .frame(maxWidth: .infinity, minHeight: 50)
            .contentShape(.rect)
        }
        .buttonStyle(.plain)
        .accessibilityLabel(count > 0 ? "\(title), \(count) drafts" : title)
        .accessibilityAddTraits(active ? .isSelected : [])
        .accessibilityFocused($focusedTab, equals: tab)
        .accessibilityIdentifier("tab-\(tab.rawValue)")
    }

    @ViewBuilder private var detail: some View {
        Group {
            if ui.workbenchTab == .evidence { EvidenceDetailView() }
            else { CaseStageView() }
        }
        .toolbar(.hidden, for: .navigationBar)
    }

    /// Presents the native sheet with the same workspace and account as its source row.
    @ViewBuilder private func sheetContent(_ sheet: ActiveSheet) -> some View {
        switch sheet {
        case .tray: SignOffTrayView()
        case .claims: StandingClaimsView()
        case .draft: DraftComposerView()
        case .signOff: SignOffModalView(dataset: ui.signOffDataset, batch: ui.signOffBatch)
        case .settings: SettingsSheet()
        }
    }
}

/// Native sheets use a form on iPad; phones get a grabber and a draggable bottom sheet.
struct WorkbenchSheetStyle: ViewModifier {
    var containerSize: CGSize
    var short = false

    /// Chooses a centered form or a draggable sheet using the presenting window’s size.
    func body(content: Content) -> some View {
        Group {
            if UIDevice.current.userInterfaceIdiom == .pad && containerSize.width >= 740 {
                let limit = containerSize.height * 0.84
                content.presentationSizing(WorkbenchFormSize(height: short ? min(480, limit) : limit))
            } else {
                content.presentationDetents(short ? [.medium, .fraction(0.9)] : [.fraction(0.9)])
                    .presentationDragIndicator(.visible)
            }
        }
        .presentationCornerRadius(22)
        .presentationBackground(Theme.paper)
    }
}

/// Preserves the handoff’s centered 540-point iPad form within the presenting window.
private struct WorkbenchFormSize: PresentationSizing {
    let height: CGFloat

    /// Returns the fixed form width and the height capped by the presenting window.
    func proposedSize(for root: PresentationSizingRoot, context: PresentationSizingContext) -> ProposedViewSize {
        ProposedViewSize(width: 540, height: height)
    }
}
