// AuthScope.swift
// The token scope rule: the bearer token goes only to the Cloud Run auth host over HTTPS.
// The local Audit Clue backend (default `http://127.0.0.1:8010`, set by the operator) never gets
// it, and a 401 from that backend never signs the user out. `HTTPTransport` is the small seam
// over `URLSession` that tests replace with a stub that records requests.

import Foundation

/// Sends one HTTP request. `URLSession` conforms; tests use a recording stub.
nonisolated protocol HTTPTransport: Sendable {
    /// Sends `request` and returns the body and response.
    func response(for request: URLRequest) async throws -> (Data, URLResponse)
}

extension URLSession: HTTPTransport {
    /// Sends `request` with `data(for:)`.
    nonisolated func response(for request: URLRequest) async throws -> (Data, URLResponse) {
        try await data(for: request)
    }
}

/// Pure rules for where the session token may go.
nonisolated enum AuthScope {
    /// True when `url` is HTTPS on `Config.Auth.host` with the default port.
    static func isAuthHost(_ url: URL?) -> Bool {
        guard let url,
              url.scheme?.lowercased() == "https",
              url.host()?.lowercased() == Config.Auth.host.lowercased()
        else { return false }
        return url.port == nil || url.port == 443
    }

    /// Returns `request` with `Authorization: Bearer <token>` when its URL is on the auth host.
    /// For every other host it removes any `Authorization` header instead.
    static func authorize(_ request: URLRequest, token: String?) -> URLRequest {
        var copy = request
        if isAuthHost(request.url), let token, !token.isEmpty {
            copy.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        } else {
            copy.setValue(nil, forHTTPHeaderField: "Authorization")
        }
        return copy
    }
}
