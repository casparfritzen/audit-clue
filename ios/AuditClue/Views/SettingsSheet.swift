// Account, device appearance and local unlock, with the existing backend connection editor.
import SwiftUI

struct SettingsSheet: View {
    @Environment(WorkbenchStore.self) private var store
    @Environment(AuthService.self) private var auth
    @Environment(WorkbenchUIState.self) private var ui
    @Environment(\.dismiss) private var dismiss
    @Environment(\.dynamicTypeSize) private var typeSize
    @AppStorage(Theme.appearanceKey) private var appearance = "dark"
    @State private var editingBackend = false
    @State private var draft = ""

    var body: some View {
        let lock = auth.deviceLock
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    HStack {
                        Text("Account").font(Theme.title(27)).accessibilityAddTraits(.isHeader)
                        Spacer()
                        Button { dismiss() } label: {
                            Image(systemName: "xmark").frame(width: 44, height: 44)
                        }.accessibilityLabel("Close account")
                    }
                    HStack(spacing: 12) {
                        Text(DocHelpers.initials(auth.name ?? auth.email ?? ""))
                            .font(Theme.ui(16, weight: .semibold)).frame(width: 48, height: 48)
                            .background(Theme.buttonSecondary, in: Circle())
                        VStack(alignment: .leading, spacing: 2) {
                            Text(auth.name ?? auth.email ?? "Google account").font(Theme.ui(17, weight: .semibold))
                            Text([auth.email, "Google"].compactMap { $0 }.joined(separator: " · "))
                                .font(Theme.ui(14)).foregroundStyle(Theme.ink2)
                        }
                    }
                    VStack(spacing: 0) {
                        let layout = typeSize.isAccessibilitySize
                            ? AnyLayout(VStackLayout(alignment: .leading, spacing: 8))
                            : AnyLayout(HStackLayout())
                        layout {
                            Text("Appearance")
                            if !typeSize.isAccessibilitySize { Spacer() }
                            Picker("Appearance", selection: $appearance) {
                                Text("Dark").tag("dark")
                                Text("Light").tag("light")
                            }
                            .pickerStyle(.segmented).frame(maxWidth: 150)
                        }
                        .frame(maxWidth: .infinity, minHeight: 56, alignment: .leading).padding(.horizontal, 14).padding(.vertical, 4)
                        Divider()
                        Toggle("Unlock with \(lock.method.name)", isOn: Binding(get: { lock.enabled }, set: { enabled in
                            if enabled { Task { await lock.verify() } }
                            else { lock.disable() }
                        }))
                        .disabled(lock.verifying || (!lock.available && !lock.enabled))
                        .tint(Theme.ok).frame(minHeight: 56).padding(.horizontal, 14)
                    }
                    .overlay { RoundedRectangle(cornerRadius: 14).strokeBorder(Theme.cardBorder) }
                    if let reason = lock.message {
                        Text(reason).font(Theme.ui(14)).foregroundStyle(Theme.bad)
                    } else if !lock.available {
                        Text("Biometric unlock is unavailable on this device.").font(Theme.ui(13)).foregroundStyle(Theme.mute)
                    }
                    if lock.enabled {
                        Button { close(); lock.lock() } label: {
                            Label("Lock workbench", systemImage: "lock").frame(maxWidth: .infinity, minHeight: 44)
                        }.buttonStyle(SecondaryButtonStyle())
                    }
                    Button(role: .destructive) {
                        close()
                        auth.signOut()
                    } label: {
                        Text("Sign out").font(Theme.ui(16, weight: .medium)).foregroundStyle(Theme.bad)
                            .frame(maxWidth: .infinity, minHeight: 50)
                            .background(Theme.buttonSecondary, in: .rect(cornerRadius: 14))
                    }
                    Button { editingBackend = true } label: {
                        HStack {
                            Label("Backend connection", systemImage: "network")
                            Spacer()
                            Image(systemName: "chevron.right").font(.caption)
                        }.frame(minHeight: 44)
                    }
                    .font(Theme.ui(14)).foregroundStyle(Theme.ink2)
                }
                .padding(20)
            }
            .background(Theme.paper)
            .toolbar(.hidden, for: .navigationBar)
            .navigationDestination(isPresented: $editingBackend) { backendEditor }
        }
        .onAppear { draft = store.backendURL; lock.refreshAvailability() }
        .preferredColorScheme(appearance == "light" ? .light : .dark)
        .foregroundStyle(Theme.ink)
        .buttonStyle(.plain)
    }

    private var backendEditor: some View {
        Form {
            Section("Backend URL") {
                TextField(Config.defaultBackendURL, text: $draft)
                    .font(Theme.mono(15)).keyboardType(.URL)
                    .textInputAutocapitalization(.never).autocorrectionDisabled()
                Button("Use default") { draft = Config.defaultBackendURL }
                if !isValid { Text("Enter a valid HTTP or HTTPS origin.").font(Theme.ui(13)).foregroundStyle(Theme.bad) }
            }
            Section("Connection") {
                LabeledContent("Current", value: store.backendURL)
                LabeledContent("Health", value: healthText)
            }
            Button("Save connection") {
                store.updateBackendURL(draft)
                editingBackend = false
            }.disabled(!isValid)
        }
        .navigationTitle("Backend connection")
        .navigationBarTitleDisplayMode(.inline)
        .toolbar(.visible, for: .navigationBar)
    }

    private var isValid: Bool {
        guard let url = URL(string: draft.trimmingCharacters(in: .whitespacesAndNewlines)),
              let scheme = url.scheme?.lowercased(), scheme == "http" || scheme == "https",
              let host = url.host(), !host.isEmpty else { return false }
        return url.user == nil && url.password == nil && url.query == nil && url.fragment == nil
            && (url.path.isEmpty || url.path == "/")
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

    /// Dismisses the account before changing the root's authentication route.
    private func close() { ui.sheet = nil; dismiss() }
}
