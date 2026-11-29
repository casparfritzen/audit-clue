// AuditClueApp.swift
// App entry point. Creates the auth service, the server-backed store, the local sign-off tray
// and the device-only UI state once, and hands them to the views through the environment.
// The sign-in gate comes first: the workbench, and every request to the local Audit Clue
// backend, starts only after `AuthService` reports a valid session.

import SwiftUI

/// The Audit Clue Workbench app.
@main
struct AuditClueApp: App {
    @State private var auth = AuthService()
    @State private var store = WorkbenchStore()
    @State private var tray = TrayStore()
    @State private var ui = WorkbenchUIState()

    var body: some Scene {
        WindowGroup {
            Group {
                if auth.isSignedIn {
                    WorkbenchView()
                        .environment(store)
                        .environment(tray)
                        .environment(ui)
                        .task { store.start() }
                        .onDisappear { store.stop() }
                } else {
                    SignInView()
                }
            }
            .environment(auth)
            .preferredColorScheme(.light)
            .tint(Theme.ink)
            .task { await auth.restore() }
        }
    }
}
