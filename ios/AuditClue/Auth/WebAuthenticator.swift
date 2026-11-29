// WebAuthenticator.swift
// Seam over Apple's `ASWebAuthenticationSession`, so `AuthService` can be tested with a stub.
// `SystemWebAuthenticator` wraps SwiftUI's `WebAuthenticationSession` (from
// `@Environment(\.webAuthenticationSession)`): it opens the Google page in the system auth sheet,
// shares cookies with Safari (`.shared`, not ephemeral), and waits for the custom-scheme callback.
// Google sign-in never runs in a `WKWebView`.

import AuthenticationServices
import SwiftUI

/// Result of one web authentication attempt.
nonisolated enum WebAuthenticationOutcome: Equatable, Sendable {
    /// The server redirected to the callback scheme. The URL carries the token; never log it.
    case callback(URL)
    /// The user closed the sheet (`ASWebAuthenticationSessionError.canceledLogin`).
    case canceled
}

/// Opens a sign-in page and waits for the callback URL.
@MainActor
protocol WebAuthenticator {
    /// Opens `url` and returns when the server redirects to `callbackScheme` or the user cancels.
    /// - Throws: Any failure other than a user cancel.
    func authenticate(url: URL, callbackScheme: String) async throws -> WebAuthenticationOutcome
}

/// `WebAuthenticator` backed by the system web authentication sheet.
@MainActor
struct SystemWebAuthenticator: WebAuthenticator {
    /// SwiftUI wrapper of `ASWebAuthenticationSession`, read from the view environment.
    let session: WebAuthenticationSession

    func authenticate(url: URL, callbackScheme: String) async throws -> WebAuthenticationOutcome {
        do {
            let callback = try await session.authenticate(
                using: url,
                callback: .customScheme(callbackScheme),
                preferredBrowserSession: .shared,
                additionalHeaderFields: [:])
            return .callback(callback)
        } catch let error as ASWebAuthenticationSessionError where error.code == .canceledLogin {
            return .canceled
        }
    }
}
