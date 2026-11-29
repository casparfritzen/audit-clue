// SettingsSheet.swift
// Backend URL setting and the signed-in account. The default is `Config.defaultBackendURL`; the
// operator can point the app at any FastAPI origin that serves CONTRACT.md §4. Saving reloads
// everything from the new server. App Transport Security allows plain HTTP to local network
// hosts only. The Account section shows the Google email and name from `/api/auth/me` and
// signs out (deletes the Keychain token and returns to the sign-in gate).

import SwiftUI

/// Sheet to change the backend URL and to sign out.
struct SettingsSheet: View {
    @Environment(WorkbenchStore.self) private var store
    @Environment(AuthService.self) private var auth
    @Environment(WorkbenchUIState.self) private var ui
    @Environment(\.dismiss) private var dismiss
    @State private var draft = ""

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    TextField("http://127.0.0.1:8010", text: $draft)
                        .font(Theme.mono(15))
                        .keyboardType(.URL)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .submitLabel(.done)
                        .onSubmit(save)
                    if !isValid {
                        Text("Enter an http:// or https:// origin, for example \(Config.defaultBackendURL).")
                            .font(.system(size: 13)).foregroundStyle(Theme.bad)
                    }
                } header: {
                    Text("Backend URL")
                } footer: {
                    Text("The simulator reaches the host Mac on 127.0.0.1. Plain HTTP works for local network hosts only.")
                }

                Section("Connection") {
                    LabeledContent("Current", value: store.backendURL)
                        .font(.system(size: 14))
                    LabeledContent("Health", value: healthText)
                        .font(.system(size: 14))
                }

                Section {
                    Button("Use default (\(Config.defaultBackendURL))") { draft = Config.defaultBackendURL }
                }

                Section {
                    LabeledContent("Email", value: auth.email ?? "Unknown")
                        .font(.system(size: 14))
                    if let name = auth.name {
                        LabeledContent("Name", value: name)
                            .font(.system(size: 14))
                    }
                    Button("Sign out", role: .destructive, action: signOut)
                } header: {
                    Text("Account")
                } footer: {
                    Text("Signed in with Google. The session token stays in this device's Keychain and goes only to \(Config.Auth.host), never to the backend above.")
                }
            }
            .navigationTitle("Settings")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { dismiss() }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Save", action: save).disabled(!isValid)
                }
            }
            .onAppear { draft = store.backendURL }
        }
    }

    private var isValid: Bool {
        guard let url = URL(string: draft.trimmingCharacters(in: .whitespaces)),
              let scheme = url.scheme?.lowercased() else { return false }
        return (scheme == "http" || scheme == "https") && url.host() != nil
    }

    private var healthText: String {
        switch store.health {
        case .loading: "Checking…"
        case .loaded: "Reachable"
        case .offline(let message, _): "Offline · \(message)"
        case .failed(let message, _): "Error · \(message)"
        case .idle, .empty: "Not checked"
        }
    }

    /// Closes the sheet, then deletes the token so the root view returns to the sign-in gate.
    private func signOut() {
        ui.sheet = nil
        dismiss()
        auth.signOut()
    }

    private func save() {
        guard isValid else { return }
        store.updateBackendURL(draft)
        dismiss()
    }
}
