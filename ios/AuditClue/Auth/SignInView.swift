// SignInView.swift
// Sign-in gate shown before the workbench. One primary action, "Sign in with Google", which
// opens the system web authentication sheet through `AuthService.signIn(using:)`. It also shows
// the honest in-between states: checking a saved session, and "can't reach the sign-in server"
// with Retry (the saved token is kept). Light editorial theme tokens from `Theme`; no logos,
// no gradients, no sample data.

import AuthenticationServices
import SwiftUI

/// Gate screen for every state except `.signedIn`.
struct SignInView: View {
    @Environment(AuthService.self) private var auth
    @Environment(\.webAuthenticationSession) private var webAuthenticationSession

    var body: some View {
        ZStack {
            Theme.canvas.ignoresSafeArea()
            VStack(alignment: .leading, spacing: 20) {
                VStack(alignment: .leading, spacing: 8) {
                    SectionCaption(text: "Audit Clue")
                    Text(title)
                        .font(.system(size: 28, weight: .semibold))
                        .foregroundStyle(Theme.ink)
                        .fixedSize(horizontal: false, vertical: true)
                }
                content
            }
            .frame(maxWidth: 400, alignment: .leading)
            .padding(.horizontal, 28)
            .padding(.vertical, 32)
        }
    }

    private var title: String {
        switch auth.state {
        case .unreachable: "Can't reach the sign-in server"
        default: "Sign in to the workbench"
        }
    }

    @ViewBuilder
    private var content: some View {
        switch auth.state {
        case .checking:
            HStack(spacing: 10) {
                ProgressView().controlSize(.small)
                Text(auth.signingIn ? "Confirming your sign-in…" : "Checking your saved session…")
                    .font(.system(size: 15)).foregroundStyle(Theme.inkBody)
            }
            .frame(minHeight: 44)
        case .unreachable(let detail):
            unreachable(detail)
        case .signedOut(let hint):
            signedOut(hint)
        case .signedIn:
            EmptyView()
        }
    }

    private func signedOut(_ hint: String?) -> some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("Use your team Google account. Google opens in a secure system sheet.")
                .font(.system(size: 15)).foregroundStyle(Theme.inkBody)
                .fixedSize(horizontal: false, vertical: true)
            if let hint {
                Banner(tone: .warn, title: hint)
            }
            Button {
                Task { await auth.signIn(using: SystemWebAuthenticator(session: webAuthenticationSession)) }
            } label: {
                Text(auth.signingIn ? "Opening Google…" : "Sign in with Google")
                    .frame(maxWidth: .infinity)
            }
            .buttonStyle(PrimaryButtonStyle())
            .disabled(auth.signingIn)
            Text("Access is limited to allowlisted team accounts.")
                .font(.system(size: 13)).foregroundStyle(Theme.ink3)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    private func unreachable(_ detail: String) -> some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("Your saved session is kept. Audit Clue needs the sign-in server to confirm it before the workbench opens.")
                .font(.system(size: 15)).foregroundStyle(Theme.inkBody)
                .fixedSize(horizontal: false, vertical: true)
            Text(detail)
                .font(.system(size: 13)).foregroundStyle(Theme.bad)
                .fixedSize(horizontal: false, vertical: true)
            Text(Config.Auth.host)
                .font(Theme.mono(12)).foregroundStyle(Theme.ink2)
                .lineLimit(2)
                .textSelection(.enabled)
            Button {
                Task { await auth.restore() }
            } label: {
                Text("Retry").frame(maxWidth: .infinity)
            }
            .buttonStyle(PrimaryButtonStyle())
        }
    }
}
