// Entry point and authentication boundary. Server reads begin after the Google session and the
// device gate open. Changing Google identity drops all account-specific in-memory stores.
import SwiftUI

@main
struct AuditClueApp: App {
    var body: some Scene {
        WindowGroup { AuditClueRootView() }
    }
}

struct AuditClueRootView: View {
    @State private var auth: AuthService
    @State private var session: AccountWorkbenchSession?
    @Environment(\.scenePhase) private var phase
    @AppStorage(Theme.appearanceKey) private var appearance = "dark"

    /// Tests inject the same AuthService using an isolated token store and transport.
    init(auth: AuthService = AuthService()) {
        _auth = State(initialValue: auth)
    }

    var body: some View {
        ZStack {
            Theme.canvas.ignoresSafeArea()
            if let account = auth.email {
                if let session, session.account == account {
                    AccountWorkbench(session: session).id(account)
                } else {
                    ProgressView().accessibilityLabel("Opening your workbench")
                }
            } else {
                SignInView()
            }
        }
        .environment(auth)
        .font(Theme.ui())
        .foregroundStyle(Theme.ink)
        .tint(Theme.ink)
        .preferredColorScheme(appearance == "light" ? .light : .dark)
        .onChange(of: phase) { _, value in
            if value == .background { auth.deviceLock.lock() }
        }
        .onChange(of: auth.email, initial: true) { _, account in
            guard session?.account != account else { return }
            session?.close()
            session = account.map(AccountWorkbenchSession.init(account:))
        }
        .task { if auth.state == .checking { await auth.restore() } }
    }
}

/// The verified identity owns these stores even while a sheet or the local lock covers the UI.
@MainActor
private final class AccountWorkbenchSession {
    let account: String
    let store = WorkbenchStore()
    let tray = TrayStore()
    let ui = WorkbenchUIState()
    let workspace = EvidenceWorkspace()

    /// Creates fresh in-memory stores for the Google identity verified by the server.
    init(account: String) { self.account = account }

    /// Cancels polling and invalidates pending reads before a new Google identity can take over.
    func close() {
        store.endSession()
        workspace.setAccount(nil)
        tray.setScope(account: nil, backendURL: store.backendURL)
    }
}

/// Keeps drafts and evidence available across a local lock. Google sign-out destroys the session.
private struct AccountWorkbench: View {
    let session: AccountWorkbenchSession
    @Environment(AuthService.self) private var auth
    @Environment(\.scenePhase) private var phase

    var body: some View {
        let store = session.store
        let workspace = session.workspace
        Group {
            switch auth.deviceLock.gate {
            case .offer: SignInView()
            case .locked, .unlocked: WorkbenchUnlockView()
            case .open:
                WorkbenchView(workspace: workspace)
                    .environment(store)
                    .environment(session.tray)
                    .environment(session.ui)
            }
        }
        .overlay {
            if phase != .active && auth.deviceLock.enabled {
                ZStack { Theme.canvas.ignoresSafeArea(); AuditClueBrand() }
                    .accessibilityHidden(true)
            }
        }
        .onChange(of: auth.deviceLock.gate, initial: true) { _, gate in
            if gate == .open {
                workspace.setAccount(session.account)
                workspace.restoreDataset(store: store)
                session.tray.setScope(account: session.account, backendURL: store.backendURL)
                if !workspace.isImported { store.start() }
            } else {
                session.ui.sheet = nil
                store.stop()
            }
        }
        .onChange(of: workspace.isImported) { _, imported in
            if imported { store.stop() }
            else if auth.deviceLock.gate == .open { store.start() }
        }
        .onChange(of: store.backendURL) { _, url in
            session.tray.setScope(account: session.account, backendURL: url)
        }
    }
}
