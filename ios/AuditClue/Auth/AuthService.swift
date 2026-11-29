// AuthService.swift
// Sign-in state for the app gate.
// - `restore()` runs on launch: no Keychain token → signed out; token → `GET /api/auth/me`.
//   200 → signed in. 401 → delete the token, signed out. Network failure → keep the token and
//   show "unreachable" with Retry, because an offline device has not lost its session.
// - `signIn(using:)` opens Google through `WebAuthenticator`, parses the callback, stores the
//   token in the Keychain, then confirms it with `/api/auth/me`. A user cancel is quiet.
// - `signOut()` deletes the token. `handleUnauthorized(from:)` signs out only for a 401 from the
//   auth host, never for a 401 from the local Audit Clue backend.
// The token is never logged, printed, or written to `UserDefaults`.

import Foundation
import Observation
import os

/// Signed-in identity from `/api/auth/me`.
nonisolated struct AuthMe: Decodable, Equatable, Sendable {
    let ok: Bool?
    let authenticated: Bool?
    let kind: String?
    let email: String?
    let name: String?
}

/// Owns the sign-in state and the session token.
@MainActor
@Observable
final class AuthService {
    /// Gate state shown by the root view.
    enum State: Equatable {
        /// A saved session is being checked.
        case checking
        /// No valid session. `hint` is a short plain-text reason, or nil.
        case signedOut(hint: String?)
        /// A token is saved but the auth server did not answer. The token is kept.
        case unreachable(detail: String)
        /// The session is valid.
        case signedIn(email: String, name: String?)
    }

    private(set) var state: State = .checking
    /// True while the Google sheet is open or its result is being confirmed.
    private(set) var signingIn = false

    let deviceLock: WorkbenchLock
    @ObservationIgnored private let tokenStore: any TokenStore
    @ObservationIgnored private var sessionGeneration = UUID()
    @ObservationIgnored private let transport: any HTTPTransport
    @ObservationIgnored private let defaults: UserDefaults
    private static let deletionPendingKey = "auditclue.pendingGoogleSignOut"
    private static let log = Logger(subsystem: "dev.auditclue.workbench", category: "auth")
    private static let decoder = JSONDecoder()

    /// Creates the service. Production uses the Keychain and `URLSession.shared`.
    init(tokenStore: any TokenStore = KeychainTokenStore(), transport: any HTTPTransport = URLSession.shared,
         deviceLock: WorkbenchLock = WorkbenchLock(), defaults: UserDefaults = .standard) {
        self.defaults = defaults
        self.deviceLock = deviceLock
        self.tokenStore = tokenStore
        self.transport = transport
    }

    /// Email of the signed-in user, or nil.
    var email: String? {
        if case .signedIn(let email, _) = state { return email }
        return nil
    }

    /// Display name of the signed-in user, or nil.
    var name: String? {
        if case .signedIn(_, let name) = state { return name }
        return nil
    }

    /// True for a verified Google identity. The device gate independently controls local access.
    var isSignedIn: Bool { email != nil }

    // MARK: Actions

    /// Checks the saved session. Called on launch and from Retry.
    func restore() async {
        guard !signingIn else { return }
        sessionGeneration = UUID()
        state = .checking
        if defaults.bool(forKey: Self.deletionPendingKey) {
            signOut()
            return
        }
        let token: String?
        do {
            token = try tokenStore.read()
        } catch {
            Self.log.error("keychain read failed: \(String(describing: error), privacy: .public)")
            state = .signedOut(hint: "Could not read the saved session. Sign in again.")
            return
        }
        guard token != nil else {
            state = .signedOut(hint: nil)
            return
        }
        await verifySession(freshGoogleSignIn: false)
    }

    /// Opens Google sign-in, stores the returned token, and confirms it.
    /// A user cancel returns to the signed-out gate with no message.
    func signIn(using authenticator: some WebAuthenticator) async {
        guard !signingIn else { return }
        let generation = UUID()
        sessionGeneration = generation
        signingIn = true
        defer { if generation == sessionGeneration { signingIn = false } }

        let outcome: WebAuthenticationOutcome
        do {
            outcome = try await authenticator.authenticate(url: Config.Auth.signInURL,
                                                           callbackScheme: Config.Auth.callbackScheme)
        } catch {
            guard generation == sessionGeneration else { return }
            Self.log.error("web authentication did not complete")
            state = .signedOut(hint: "Sign-in did not finish. Try again.")
            return
        }
        guard generation == sessionGeneration else { return }
        guard case .callback(let url) = outcome else {
            Self.log.info("sign-in canceled")
            state = .signedOut(hint: nil)
            return
        }

        let callback: AuthCallback
        do {
            callback = try AuthCallback.parse(url)
        } catch {
            Self.log.error("callback rejected: \(String(describing: error), privacy: .public)")
            state = .signedOut(hint: "Sign-in returned an unexpected answer. Try again.")
            return
        }
        do {
            try tokenStore.save(callback.token)
            defaults.removeObject(forKey: Self.deletionPendingKey)
        } catch {
            Self.log.error("keychain save failed: \(String(describing: error), privacy: .public)")
            state = .signedOut(hint: "Could not save the session in the Keychain.")
            return
        }
        await verifySession(freshGoogleSignIn: true)
    }

    /// Deletes the token and returns to the sign-in gate.
    func signOut() {
        let removed = clearToken()
        state = .signedOut(hint: removed ? nil : "This device could not remove the saved session. Unlock the device and sign in again.")
        Self.log.info("signed out")
    }

    /// Signs out after a 401, but only when the 401 came from the auth host.
    /// - Returns: True when the session was cleared.
    @discardableResult
    func handleUnauthorized(from url: URL?) -> Bool {
        guard AuthScope.isAuthHost(url) else { return false }
        clearToken()
        state = .signedOut(hint: "Your session ended. Sign in again.")
        Self.log.info("auth host answered 401; session cleared")
        return true
    }

    // MARK: HTTP

    /// Sends a request. The bearer token is attached only for the auth host, and a 401 from the
    /// auth host signs out. Requests to any other host go out without the token.
    func send(_ request: URLRequest) async throws -> (Data, HTTPURLResponse) {
        let generation = sessionGeneration
        let token = defaults.bool(forKey: Self.deletionPendingKey) ? nil : try? tokenStore.read()
        let (data, response) = try await transport.response(for: AuthScope.authorize(request, token: token))
        guard let http = response as? HTTPURLResponse else { throw URLError(.badServerResponse) }
        if http.statusCode == 401, generation == sessionGeneration { handleUnauthorized(from: request.url) }
        return (data, http)
    }

    /// Calls `/api/auth/me` and moves to the matching state.
    private func verifySession(freshGoogleSignIn: Bool) async {
        let generation = sessionGeneration
        state = .checking
        var request = URLRequest(url: Config.Auth.meURL, timeoutInterval: Config.Auth.meTimeout)
        request.httpMethod = "GET"
        request.setValue("application/json", forHTTPHeaderField: "Accept")

        let result: (data: Data, response: HTTPURLResponse)
        do {
            result = try await send(request)
        } catch {
            guard generation == sessionGeneration else { return }
            Self.log.error("auth/me unreachable: \(String(describing: error), privacy: .public)")
            state = .unreachable(detail: Self.describe(error))
            return
        }
        guard generation == sessionGeneration else { return }
        let (data, response) = result
        Self.log.info("auth/me status \(response.statusCode)")

        switch response.statusCode {
        case 200:
            guard let me = try? Self.decoder.decode(AuthMe.self, from: data) else {
                state = .unreachable(detail: "The sign-in server sent an answer this app cannot read.")
                return
            }
            guard me.authenticated == true, me.kind == "google",
                  let email = me.email?.trimmingCharacters(in: .whitespacesAndNewlines), !email.isEmpty else {
                clearToken()
                state = .signedOut(hint: "Your session ended. Sign in again.")
                return
            }
            deviceLock.begin(account: email, freshGoogleSignIn: freshGoogleSignIn)
            state = .signedIn(email: email, name: me.name.flatMap { $0.isEmpty ? nil : $0 })
        case 401:
            // `send` already cleared the token and set the signed-out hint.
            break
        default:
            state = .unreachable(detail: "The sign-in server answered HTTP \(response.statusCode).")
        }
    }

    /// Deletes the token and logs (without the token) when the Keychain refuses.
    @discardableResult
    private func clearToken() -> Bool {
        sessionGeneration = UUID()
        signingIn = false
        deviceLock.clear()
        do {
            try tokenStore.delete()
            defaults.removeObject(forKey: Self.deletionPendingKey)
            return true
        } catch {
            // A locked or otherwise unavailable Keychain must not restore this session on relaunch.
            defaults.set(true, forKey: Self.deletionPendingKey)
            Self.log.error("keychain deletion deferred until the device is available")
            return false
        }
    }

    /// Short operator-facing text for a transport error.
    private static func describe(_ error: any Error) -> String {
        if let urlError = error as? URLError {
            switch urlError.code {
            case .timedOut: return "No answer within \(Int(Config.Auth.meTimeout)) s."
            case .notConnectedToInternet: return "This device is offline."
            default: return urlError.localizedDescription
            }
        }
        return error.localizedDescription
    }
}
