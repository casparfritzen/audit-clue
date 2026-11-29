// AuthCallbackTests.swift
// Checks the parser of the auth server's final redirect (`auditclue://auth?token=…&email=…`):
// valid URLs, percent-encoded email, missing or empty token, wrong scheme and wrong host, and
// that the parsed value never prints its token.

import Foundation
import Testing
@testable import AuditClue

@Suite("Auth callback parsing")
struct AuthCallbackTests {
    private func url(_ string: String) throws -> URL {
        try #require(URL(string: string))
    }

    @Test func `valid callback yields token and email`() throws {
        let callback = try AuthCallback.parse(url("auditclue://auth?token=abc.DEF-123&email=jon@example.com"))
        #expect(callback.token == "abc.DEF-123")
        #expect(callback.email == "jon@example.com")
    }

    @Test func `percent-encoded email and token are decoded`() throws {
        let callback = try AuthCallback.parse(url("auditclue://auth?token=a%2Fb%3Dc&email=jon%2Btest%40example.com"))
        #expect(callback.token == "a/b=c")
        #expect(callback.email == "jon+test@example.com")
    }

    @Test func `scheme and host compare case-insensitively`() throws {
        let callback = try AuthCallback.parse(url("AuditClue://AUTH?token=t1"))
        #expect(callback.token == "t1")
        #expect(callback.email == nil)
    }

    @Test func `missing token is rejected`() throws {
        #expect(throws: AuthCallbackError.missingToken) {
            try AuthCallback.parse(url("auditclue://auth?email=jon%40example.com"))
        }
        #expect(throws: AuthCallbackError.missingToken) {
            try AuthCallback.parse(url("auditclue://auth"))
        }
    }

    @Test func `empty token is rejected`() throws {
        #expect(throws: AuthCallbackError.emptyToken) {
            try AuthCallback.parse(url("auditclue://auth?token=&email=jon%40example.com"))
        }
        #expect(throws: AuthCallbackError.emptyToken) {
            try AuthCallback.parse(url("auditclue://auth?token"))
        }
    }

    @Test func `wrong scheme is rejected`() throws {
        #expect(throws: AuthCallbackError.wrongScheme) {
            try AuthCallback.parse(url("https://auth?token=abc"))
        }
        #expect(throws: AuthCallbackError.wrongScheme) {
            try AuthCallback.parse(url("evilclue://auth?token=abc"))
        }
    }

    @Test func `wrong host is rejected`() throws {
        #expect(throws: AuthCallbackError.wrongHost) {
            try AuthCallback.parse(url("auditclue://login?token=abc"))
        }
        #expect(throws: AuthCallbackError.wrongHost) {
            try AuthCallback.parse(url("auditclue:///auth?token=abc"))
        }
    }

    @Test func `description never contains the token`() throws {
        let callback = try AuthCallback.parse(url("auditclue://auth?token=SECRET-TOKEN-VALUE&email=a%40b.c"))
        #expect(!"\(callback)".contains("SECRET-TOKEN-VALUE"))
        #expect(!String(reflecting: callback).contains("SECRET-TOKEN-VALUE"))
    }

    @Test func `sign-in URL targets the auth host with the ios client flag`() throws {
        let components = try #require(URLComponents(url: Config.Auth.signInURL, resolvingAgainstBaseURL: false))
        #expect(components.scheme == "https")
        #expect(components.host == Config.Auth.host)
        #expect(components.path == "/auth/google")
        #expect(components.queryItems == [URLQueryItem(name: "client", value: "ios")])
        #expect(Config.Auth.meURL.absoluteString == "https://\(Config.Auth.host)/api/auth/me")
    }
}
