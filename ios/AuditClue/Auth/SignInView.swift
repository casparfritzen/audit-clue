// Native sign-in, biometric enrollment and returning-user unlock screens.
import AuthenticationServices
import SwiftUI

/// Brand lockup shared by sign-in, local unlock and the app-switcher cover.
struct AuditClueBrand: View {
    var large = false
    var body: some View {
        HStack(spacing: 10) {
            RoundedRectangle(cornerRadius: 6).fill(Theme.ink)
                .frame(width: large ? 26 : 24, height: large ? 26 : 24)
                .accessibilityHidden(true)
            Text("Audit Clue").font(Theme.ui(large ? 19 : 17, weight: .semibold))
        }
    }
}

/// Opens the secure Google sheet and offers local biometrics after verified sign-in.
struct SignInView: View {
    @Environment(AuthService.self) private var auth
    @Environment(\.webAuthenticationSession) private var webSession

    var body: some View {
        GeometryReader { frame in
            ScrollView {
                VStack(alignment: .leading, spacing: 28) {
                    AuditClueBrand()
                    VStack(alignment: .leading, spacing: 10) {
                        Text(heading)
                            .font(Theme.title(38))
                            .accessibilityAddTraits(.isHeader)
                        Text(subtitle)
                            .font(Theme.ui(16)).foregroundStyle(Theme.ink2)
                    }
                    content
                    VStack(alignment: .leading, spacing: 18) {
                        Rectangle().fill(Theme.line).frame(height: 1)
                        Text("Access is limited to approved team accounts.")
                            .font(Theme.ui(13)).foregroundStyle(Theme.mute)
                    }
                }
                .frame(maxWidth: 400, alignment: .leading)
                .padding(.horizontal, 28)
                .padding(.top, 32).padding(.bottom, 60)
                .frame(maxWidth: .infinity, minHeight: frame.size.height, alignment: .center)
            }
            .scrollBounceBehavior(.basedOnSize)
        }
        .foregroundStyle(Theme.ink)
        .background(Theme.canvas.ignoresSafeArea())
    }

    private var heading: String {
        if case .unreachable = auth.state { return "Can’t reach the sign-in server" }
        return "Sign in to your workbench"
    }

    private var subtitle: String {
        if case .unreachable = auth.state { return "Your saved session is on this device. Retry to confirm it and open your workbench." }
        return "Use your firm’s Google Workspace account to open your schemes, evidence and drafts."
    }

    @ViewBuilder private var content: some View {
        switch auth.state {
        case .signedIn:
            offer
        case .unreachable(let detail):
            VStack(alignment: .leading, spacing: 12) {
                Text(detail).font(Theme.ui(14)).foregroundStyle(Theme.bad)
                Button { Task { await auth.restore() } } label: { Text("Retry").frame(maxWidth: .infinity) }
                    .buttonStyle(PrimaryButtonStyle())
                Button { auth.signOut() } label: {
                    Text("Use a different account").font(Theme.ui(15)).frame(minHeight: 44).contentShape(.rect)
                }
            }
        case .checking where !auth.signingIn:
            HStack(spacing: 12) {
                ProgressView()
                Text("Checking your saved session…").font(Theme.ui(15)).foregroundStyle(Theme.ink2)
            }.frame(minHeight: 52)
        default:
            VStack(alignment: .leading, spacing: 12) {
                if case .signedOut(let hint?) = auth.state {
                    Banner(tone: .warn, title: hint)
                }
                Button {
                    Task { await auth.signIn(using: SystemWebAuthenticator(session: webSession)) }
                } label: {
                    HStack(spacing: 12) {
                        if auth.signingIn { ProgressView().controlSize(.small) }
                        else { Image("GoogleMark").resizable().scaledToFit().frame(width: 18, height: 18).accessibilityHidden(true) }
                        Text(auth.signingIn ? "Signing in…" : "Continue with Google").font(Theme.ui(16, weight: .medium))
                    }
                    .frame(maxWidth: .infinity, minHeight: 52)
                    .background(Theme.paper, in: .rect(cornerRadius: 14))
                    .overlay { RoundedRectangle(cornerRadius: 14).strokeBorder(Theme.strongBorder) }
                    .opacity(auth.signingIn ? 0.6 : 1)
                }
                .buttonStyle(.plain)
                .disabled(auth.signingIn)
                .accessibilityIdentifier("googleSignIn")
            }
        }
    }

    private var offer: some View {
        let lock = auth.deviceLock
        return VStack(alignment: .leading, spacing: 14) {
            HStack(spacing: 12) {
                Image(systemName: lock.method.icon).font(.system(size: 22))
                    .frame(width: 44, height: 44).background(Theme.buttonSecondary, in: .rect(cornerRadius: 12))
                VStack(alignment: .leading, spacing: 3) {
                    Text("Unlock with \(lock.method.name) next time?").font(Theme.ui(16, weight: .medium))
                    Text("You stay signed in to Google. \(lock.method.name) opens the app when you come back.")
                        .font(Theme.ui(14)).foregroundStyle(Theme.ink2)
                }
            }
            if let message = lock.message { Text(message).font(Theme.ui(14)).foregroundStyle(Theme.bad) }
            Button { Task { await lock.verify() } } label: {
                Text(lock.verifying ? "Verifying…" : "Turn on \(lock.method.name)").frame(maxWidth: .infinity)
            }.buttonStyle(PrimaryButtonStyle()).disabled(lock.verifying)
            Button { lock.disable() } label: {
                Text("Not now").font(Theme.ui(15)).foregroundStyle(Theme.ink2)
                    .frame(maxWidth: .infinity, minHeight: 44).contentShape(.rect)
            }.buttonStyle(.plain)
        }
        .padding(18)
        .background(Theme.paper, in: .rect(cornerRadius: 16))
        .overlay { RoundedRectangle(cornerRadius: 16).strokeBorder(Theme.cardBorder) }
    }
}

/// Keeps all workbench content behind the returning user's real device challenge.
struct WorkbenchUnlockView: View {
    @Environment(AuthService.self) private var auth

    var body: some View {
        let lock = auth.deviceLock
        let done = lock.gate == .unlocked
        let title = done ? "Unlocked" : lock.verifying ? (lock.method == .face ? "Looking for you…" : "Verifying…") : "Unlock with \(lock.method.name)"
        ScrollView {
            VStack(spacing: 28) {
                AuditClueBrand(large: true)
                Button { Task { await lock.verify() } } label: {
                    Image(systemName: done ? "checkmark" : lock.method.icon)
                        .symbolEffect(.pulse, isActive: lock.verifying && !done)
                        .font(.system(size: 44, weight: .regular)).foregroundStyle(done ? Theme.ok : Theme.ink)
                        .frame(width: 96, height: 96)
                        .background(Theme.paper, in: .rect(cornerRadius: 28))
                        .overlay { RoundedRectangle(cornerRadius: 28).strokeBorder(Theme.strongBorder) }
                }
                .buttonStyle(.plain).disabled(lock.verifying).accessibilityLabel(title)
                VStack(spacing: 4) {
                    Text(title).font(Theme.ui(17, weight: .medium))
                    Text([auth.name, auth.email].compactMap { $0 }.joined(separator: " · "))
                        .font(Theme.ui(14)).foregroundStyle(Theme.ink2)
                    if let message = lock.message {
                        Text(message).font(Theme.ui(14)).foregroundStyle(Theme.bad).padding(.top, 8)
                    }
                }.multilineTextAlignment(.center)
                Button { auth.signOut() } label: {
                    Text("Use a different account").font(Theme.ui(15)).foregroundStyle(Theme.ink2)
                        .padding(.horizontal, 16).frame(minHeight: 44).contentShape(.rect)
                }.buttonStyle(.plain)
            }
            .padding(32)
            .frame(maxWidth: .infinity)
        }
        .defaultScrollAnchor(.center, for: .alignment)
        .scrollBounceBehavior(.basedOnSize)
        .foregroundStyle(Theme.ink)
        .background(Theme.canvas.ignoresSafeArea())
    }
}
