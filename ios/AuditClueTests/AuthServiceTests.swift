// AuthServiceTests.swift
// Checks the sign-in state machine and the token scope with an in-memory token store, a
// recording HTTP stub and a stub web authenticator:
// - `/api/auth/me` 200 → signed in; 401 (plain-text body) → token deleted; offline → token kept.
// - A 401 from the auth host clears the token; a 401 from the local backend does not.
// - The bearer token goes to the auth host only.
// - Sign-in success, user cancel (quiet) and a bad callback.
// - One round trip through the real Keychain store on the simulator.

import Foundation
import Synchronization
import Testing
@testable import AuditClue

// MARK: Fakes

/// `TokenStore` held in memory.
private final class InMemoryTokenStore: TokenStore {
    private let value: Mutex<String?>
    private let deleteBlocked = Mutex(false)

    init(_ token: String? = nil) { value = Mutex(token) }

    var current: String? { value.withLock { $0 } }

    func read() throws -> String? { value.withLock { $0 } }
    func save(_ token: String) throws { value.withLock { $0 = token } }
    /// Makes Keychain deletion fail or succeed for a sign-out recovery test.
    func blockDeletion(_ blocked: Bool) { deleteBlocked.withLock { $0 = blocked } }

    func delete() throws {
        if deleteBlocked.withLock({ $0 }) { throw KeychainError.unexpectedStatus(-1) }
        value.withLock { $0 = nil }
    }
}

/// `HTTPTransport` that records every request and answers from a handler.
private final class StubTransport: HTTPTransport {
    typealias Handler = @Sendable (URLRequest) throws -> (status: Int, body: String)
    private let handler: Handler
    private let recorded = Mutex<[URLRequest]>([])

    init(_ handler: @escaping Handler) { self.handler = handler }

    var requests: [URLRequest] { recorded.withLock { $0 } }

    func response(for request: URLRequest) async throws -> (Data, URLResponse) {
        recorded.withLock { $0.append(request) }
        let (status, body) = try handler(request)
        guard let url = request.url,
              let response = HTTPURLResponse(url: url, statusCode: status, httpVersion: "HTTP/1.1", headerFields: nil)
        else { throw URLError(.badURL) }
        return (Data(body.utf8), response)
    }
}

/// `WebAuthenticator` that returns a fixed outcome and records the URL it was asked to open.
@MainActor
private final class StubAuthenticator: WebAuthenticator {
    let outcome: WebAuthenticationOutcome
    private(set) var openedURL: URL?
    private(set) var openedScheme: String?
    var whileOpen: (() -> Void)?

    init(_ outcome: WebAuthenticationOutcome) { self.outcome = outcome }

    func authenticate(url: URL, callbackScheme: String) async throws -> WebAuthenticationOutcome {
        openedURL = url
        openedScheme = callbackScheme
        whileOpen?()
        return outcome
    }
}

/// Lets the test revoke a session while a genuine verification request is still pending.
private actor DelayedTransport: HTTPTransport {
    let started: AsyncStream<Void>
    private let startSignal: AsyncStream<Void>.Continuation
    private var answer: CheckedContinuation<Void, Never>?

    /// Creates a signal the test can await before revoking the session.
    init() {
        (started, startSignal) = AsyncStream.makeStream()
    }

    /// Holds a successful server reply until the test releases it.
    func response(for request: URLRequest) async throws -> (Data, URLResponse) {
        await withCheckedContinuation { continuation in
            answer = continuation
            startSignal.yield(())
        }
        return (Data(meOK.utf8), HTTPURLResponse(url: Config.Auth.meURL, statusCode: 200,
                                                httpVersion: nil, headerFields: nil)!)
    }

    /// Releases the pending verification reply after the test changes the session.
    func complete() { answer?.resume(); answer = nil }
}

private let meOK = #"{"ok":true,"authenticated":true,"kind":"google","email":"jon@example.com","name":"Jon Doe"}"#
private let localStart2fa = URL(string: "http://127.0.0.1:8010/api/datasets/practice/accuse/start-2fa")!

// MARK: Tests

@MainActor
@Suite("Auth service")
struct AuthServiceTests {
    @Test func `restore without a token signs out with no request`() async {
        let store = InMemoryTokenStore()
        let transport = StubTransport { _ in (200, meOK) }
        let auth = AuthService(tokenStore: store, transport: transport)
        await auth.restore()
        #expect(auth.state == .signedOut(hint: nil))
        #expect(transport.requests.isEmpty)
    }

    @Test func `me 200 signs in with email and name`() async throws {
        let store = InMemoryTokenStore("tok-1")
        let transport = StubTransport { _ in (200, meOK) }
        let auth = AuthService(tokenStore: store, transport: transport)
        await auth.restore()
        #expect(auth.state == .signedIn(email: "jon@example.com", name: "Jon Doe"))
        #expect(auth.isSignedIn)
        #expect(store.current == "tok-1")
        let request = try #require(transport.requests.first)
        #expect(request.url == Config.Auth.meURL)
        #expect(request.value(forHTTPHeaderField: "Authorization") == "Bearer tok-1")
    }

    @Test func `me 401 with plain-text body deletes the token and signs out`() async {
        let store = InMemoryTokenStore("expired")
        let transport = StubTransport { _ in (401, "Unauthorized") }
        let auth = AuthService(tokenStore: store, transport: transport)
        await auth.restore()
        #expect(store.current == nil)
        guard case .signedOut(let hint) = auth.state else {
            Issue.record("expected signedOut, got \(auth.state)")
            return
        }
        #expect(hint != nil)
    }

    @Test func `network failure keeps the token and reports unreachable`() async {
        let store = InMemoryTokenStore("tok-offline")
        let transport = StubTransport { _ in throw URLError(.notConnectedToInternet) }
        let auth = AuthService(tokenStore: store, transport: transport)
        await auth.restore()
        #expect(store.current == "tok-offline")
        guard case .unreachable = auth.state else {
            Issue.record("expected unreachable, got \(auth.state)")
            return
        }
        #expect(!auth.isSignedIn)
    }

    @Test func `server error keeps the token`() async {
        let store = InMemoryTokenStore("tok-503")
        let auth = AuthService(tokenStore: store, transport: StubTransport { _ in (503, "overloaded") })
        await auth.restore()
        #expect(store.current == "tok-503")
        #expect(auth.state == .unreachable(detail: "The sign-in server answered HTTP 503."))
    }

    @Test func `401 from the auth host clears the token`() async throws {
        let store = InMemoryTokenStore("tok-2")
        let transport = StubTransport { _ in (200, meOK) }
        let auth = AuthService(tokenStore: store, transport: transport)
        await auth.restore()
        #expect(auth.isSignedIn)

        let url = try #require(URL(string: "https://\(Config.Auth.host)/api/anything"))
        #expect(auth.handleUnauthorized(from: url))
        #expect(store.current == nil)
        #expect(!auth.isSignedIn)
    }

    @Test func `401 from the local backend does not sign out`() async throws {
        let store = InMemoryTokenStore("tok-3")
        let transport = StubTransport { request in
            request.url?.host() == "127.0.0.1" ? (401, #"{"detail":{"error":"bad_passphrase"}}"#) : (200, meOK)
        }
        let auth = AuthService(tokenStore: store, transport: transport)
        await auth.restore()
        #expect(auth.isSignedIn)

        #expect(!auth.handleUnauthorized(from: localStart2fa))
        var request = URLRequest(url: localStart2fa)
        request.httpMethod = "POST"
        let (_, response) = try await auth.send(request)
        #expect(response.statusCode == 401)
        #expect(store.current == "tok-3")
        #expect(auth.state == .signedIn(email: "jon@example.com", name: "Jon Doe"))
    }

    @Test func `token is attached only for the auth host`() async throws {
        let store = InMemoryTokenStore("tok-scope")
        let transport = StubTransport { _ in (200, "{}") }
        let auth = AuthService(tokenStore: store, transport: transport)

        let targets = [
            "https://\(Config.Auth.host)/api/auth/me",
            "http://127.0.0.1:8010/api/health",
            "http://localhost:8010/api/health",
            "http://\(Config.Auth.host)/api/auth/me",
            "https://\(Config.Auth.host):8443/api/auth/me",
            "https://\(Config.Auth.host).evil.example/api/auth/me",
        ]
        for target in targets {
            var request = URLRequest(url: try #require(URL(string: target)))
            // A stray header on a non-auth request must be stripped, not forwarded.
            request.setValue("Bearer leaked", forHTTPHeaderField: "Authorization")
            _ = try await auth.send(request)
        }
        let headers = transport.requests.map { $0.value(forHTTPHeaderField: "Authorization") }
        #expect(headers == ["Bearer tok-scope", nil, nil, nil, nil, nil])
    }

    @Test func `sign-in stores the callback token and confirms it`() async throws {
        let store = InMemoryTokenStore()
        let transport = StubTransport { _ in (200, meOK) }
        let auth = AuthService(tokenStore: store, transport: transport)
        let callback = try #require(URL(string: "auditclue://auth?token=new-token&email=jon%40example.com"))
        let authenticator = StubAuthenticator(.callback(callback))

        await auth.signIn(using: authenticator)

        #expect(authenticator.openedURL == Config.Auth.signInURL)
        #expect(authenticator.openedScheme == "auditclue")
        #expect(store.current == "new-token")
        #expect(auth.state == .signedIn(email: "jon@example.com", name: "Jon Doe"))
        #expect(transport.requests.first?.value(forHTTPHeaderField: "Authorization") == "Bearer new-token")
        #expect(!auth.signingIn)
    }

    /// Rejects callback-provided identity unless the server confirms an authenticated Google user.
    @Test func `callback identity cannot supply a missing or unauthorized server identity`() async throws {
        let callback = try #require(URL(string: "auditclue://auth?token=test-session&email=user%40example.test"))
        for body in [
            #"{"authenticated":true,"kind":"google"}"#,
            #"{"authenticated":false,"kind":"google","email":"user@example.test"}"#,
            #"{"authenticated":true,"kind":"password","email":"user@example.test"}"#,
        ] {
            let tokenStore = InMemoryTokenStore()
            let auth = AuthService(tokenStore: tokenStore, transport: StubTransport { _ in (200, body) })
            await auth.signIn(using: StubAuthenticator(.callback(callback)))
            #expect(!auth.isSignedIn)
            #expect(auth.deviceLock.gate == .locked)
            #expect(tokenStore.current == nil)
        }
    }

    /// Revokes the session while the browser is open, then delivers its callback.
    @Test func `a callback arriving after sign-out cannot replace the deleted token`() async throws {
        let tokens = InMemoryTokenStore()
        let transport = StubTransport { _ in (200, meOK) }
        let auth = AuthService(tokenStore: tokens, transport: transport)
        let url = try #require(URL(string: "auditclue://auth?token=test-session"))
        let authenticator = StubAuthenticator(.callback(url))
        authenticator.whileOpen = { auth.signOut() }
        await auth.signIn(using: authenticator)
        #expect(tokens.current == nil)
        #expect(transport.requests.isEmpty)
        #expect(auth.state == .signedOut(hint: nil))
    }

    /// Signs out while the server verifies a saved token, then delivers the successful reply.
    @Test func `a delayed successful restore cannot reopen a signed-out workbench`() async {
        let tokens = InMemoryTokenStore("test-session")
        let transport = DelayedTransport()
        let auth = AuthService(tokenStore: tokens, transport: transport)
        let pending = Task { await auth.restore() }
        for await _ in transport.started { break }
        auth.signOut()
        await transport.complete()
        await pending.value
        #expect(auth.state == .signedOut(hint: nil))
        #expect(auth.deviceLock.gate == .locked)
        #expect(tokens.current == nil)
    }

    /// Keeps a failed sign-out closed across relaunch and retries credential deletion.
    @Test func `failed credential deletion cannot restore the old session on relaunch`() async throws {
        let tokens = InMemoryTokenStore("test-session")
        let transport = StubTransport { _ in (200, meOK) }
        let defaults = try #require(UserDefaults(suiteName: "failed-clear.\(UUID().uuidString)"))
        let auth = AuthService(tokenStore: tokens, transport: transport, defaults: defaults)
        tokens.blockDeletion(true)
        auth.signOut()
        let relaunched = AuthService(tokenStore: tokens, transport: transport, defaults: defaults)
        await relaunched.restore()
        #expect(!relaunched.isSignedIn && transport.requests.isEmpty)
        tokens.blockDeletion(false)
        await relaunched.restore()
        #expect(tokens.current == nil)
        #expect(relaunched.state == .signedOut(hint: nil))
    }

    @Test func `cancel returns quietly to the gate`() async {
        let store = InMemoryTokenStore()
        let transport = StubTransport { _ in (200, meOK) }
        let auth = AuthService(tokenStore: store, transport: transport)
        await auth.restore()

        await auth.signIn(using: StubAuthenticator(.canceled))

        #expect(auth.state == .signedOut(hint: nil))
        #expect(store.current == nil)
        #expect(transport.requests.isEmpty)
    }

    @Test func `callback without a token stores nothing`() async throws {
        let store = InMemoryTokenStore()
        let transport = StubTransport { _ in (200, meOK) }
        let auth = AuthService(tokenStore: store, transport: transport)
        let callback = try #require(URL(string: "auditclue://auth?email=jon%40example.com"))

        await auth.signIn(using: StubAuthenticator(.callback(callback)))

        #expect(store.current == nil)
        #expect(transport.requests.isEmpty)
        guard case .signedOut(let hint) = auth.state else {
            Issue.record("expected signedOut, got \(auth.state)")
            return
        }
        #expect(hint != nil)
    }

    @Test func `sign-out deletes the token`() async {
        let store = InMemoryTokenStore("tok-4")
        let auth = AuthService(tokenStore: store, transport: StubTransport { _ in (200, meOK) })
        await auth.restore()
        #expect(auth.isSignedIn)
        auth.signOut()
        #expect(store.current == nil)
        #expect(auth.state == .signedOut(hint: nil))
    }
}

@Suite("Keychain token store")
struct KeychainTokenStoreTests {
    @Test func `round trip through the simulator keychain`() throws {
        let store = KeychainTokenStore(service: "dev.auditclue.workbench.tests.\(UUID().uuidString)",
                                       account: "round-trip")
        defer { try? store.delete() }
        #expect(try store.read() == nil)
        try store.save("first")
        #expect(try store.read() == "first")
        try store.save("second")
        #expect(try store.read() == "second")
        try store.delete()
        #expect(try store.read() == nil)
        try store.delete()
    }
}
