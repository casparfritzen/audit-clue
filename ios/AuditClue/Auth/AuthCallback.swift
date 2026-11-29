// AuthCallback.swift
// Pure parser for the auth server's final redirect, `auditclue://auth?token=<t>&email=<e>`.
// `ASWebAuthenticationSession` hands this URL to the app after Google sign-in. The parser checks
// the scheme and host, then reads `token` and `email` from the percent-decoded query items.
// It never logs the URL, because the URL carries the session token.

import Foundation

/// Reasons a callback URL is not a usable sign-in result.
nonisolated enum AuthCallbackError: Error, Equatable, Sendable {
    /// The URL scheme is not `Config.Auth.callbackScheme`.
    case wrongScheme
    /// The URL host is not `Config.Auth.callbackHost`.
    case wrongHost
    /// The query has no `token` item.
    case missingToken
    /// The `token` item is present but empty.
    case emptyToken
}

/// Token and email read from a valid callback URL.
nonisolated struct AuthCallback: Equatable, Sendable, CustomStringConvertible, CustomDebugStringConvertible {
    /// Bearer token for the auth server. Store it in the Keychain only.
    let token: String
    /// Signed-in Google email, or nil when the server sent none.
    let email: String?

    /// Description without the token, so string interpolation never leaks it.
    var description: String { "AuthCallback(token: <redacted>, email: \(email ?? "nil"))" }
    var debugDescription: String { description }

    /// Parses a callback URL.
    /// - Parameters:
    ///   - url: The URL that `ASWebAuthenticationSession` returned.
    ///   - scheme: Expected scheme (case-insensitive).
    ///   - host: Expected host (case-insensitive).
    /// - Throws: `AuthCallbackError` when the URL is not a usable sign-in result.
    static func parse(_ url: URL,
                      scheme: String = Config.Auth.callbackScheme,
                      host: String = Config.Auth.callbackHost) throws(AuthCallbackError) -> AuthCallback {
        guard let components = URLComponents(url: url, resolvingAgainstBaseURL: false),
              components.scheme?.lowercased() == scheme.lowercased()
        else { throw .wrongScheme }
        guard components.host?.lowercased() == host.lowercased() else { throw .wrongHost }
        let items = components.queryItems ?? []
        guard let tokenItem = items.first(where: { $0.name == "token" }) else { throw .missingToken }
        let token = (tokenItem.value ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        guard !token.isEmpty else { throw .emptyToken }
        let email = items.first(where: { $0.name == "email" })?.value?
            .trimmingCharacters(in: .whitespacesAndNewlines)
        return AuthCallback(token: token, email: email?.isEmpty == false ? email : nil)
    }
}
