// Config.swift
// Every tunable of the iOS workbench in one place: backend URL default, request timeouts,
// contract bounds (CONTRACT.md §4.9), check order and labels, and dataset labels.
// Views and stores read limits from here and never hardcode them.

import Foundation

/// Central configuration for the Audit Clue iOS workbench.
nonisolated enum Config {
    /// Default FastAPI origin. The iOS Simulator reaches the host Mac on 127.0.0.1.
    /// The operator changes it in the Settings sheet; the value persists in `UserDefaults`.
    static let defaultBackendURL = "http://127.0.0.1:8010"

    /// `UserDefaults` key that stores the operator-chosen backend URL.
    static let backendURLDefaultsKey = "backendURL"

    /// Google sign-in through the team Cloud Run auth server. The server holds the OAuth client
    /// and exchanges the code itself, so the app carries no client id, client secret or password.
    enum Auth {
        /// Origin of the Cloud Run auth server. The bearer token goes to this origin only.
        static let origin = "https://bbh26-warroom-540563312067.europe-west1.run.app"

        /// Host part of `origin`, compared case-insensitively before a token is attached.
        static let host = "bbh26-warroom-540563312067.europe-west1.run.app"

        /// Path that starts the Google flow (PKCE S256 on the server).
        static let signInPath = "/auth/google"

        /// Query that tells the server to finish with the app callback instead of a web cookie.
        static let signInQuery = [URLQueryItem(name: "client", value: "ios")]

        /// Path that validates a bearer token and returns the signed-in email and name.
        static let mePath = "/api/auth/me"

        /// URL scheme of the server's final redirect: `auditclue://auth?token=…&email=…`.
        static let callbackScheme = "auditclue"

        /// Host part of the callback URL.
        static let callbackHost = "auth"

        /// Keychain item that holds the session token (`kSecClassGenericPassword`).
        static let keychainService = "dev.auditclue.workbench.auth"
        static let keychainAccount = "google-session-token"

        /// Timeout of the `/api/auth/me` session check, in seconds.
        static let meTimeout: TimeInterval = 10

        /// Full URL that opens the Google sign-in sheet.
        static var signInURL: URL { url(path: signInPath, query: signInQuery) }

        /// Full URL of the session check.
        static var meURL: URL { url(path: mePath, query: []) }

        /// Builds a URL on `origin`. A malformed constant is a programmer error, so it traps.
        private static func url(path: String, query: [URLQueryItem]) -> URL {
            guard var components = URLComponents(string: origin) else {
                preconditionFailure("Config.Auth.origin is not a URL")
            }
            components.path = path
            components.queryItems = query.isEmpty ? nil : query
            guard let url = components.url else { preconditionFailure("Config.Auth path \(path) is not a URL") }
            return url
        }
    }

    /// Request timeouts in seconds. Metered and write calls use the 90 s contract timeout.
    enum Timeout {
        static let health: TimeInterval = 6
        static let read: TimeInterval = 15
        static let pbcRequest: TimeInterval = 90
        static let reading: TimeInterval = 120
        static let start2fa: TimeInterval = 30
        static let confirm: TimeInterval = 90
        static let image: TimeInterval = 20
    }

    /// Interval for the background `/api/health` refresh, in seconds.
    static let healthPollSeconds: UInt64 = 60

    /// Bounds from CONTRACT.md section 4.9.
    enum DraftLimits {
        static let maxDrafts = 10
        static let reasoningMin = 50
        static let reasoningMax = 4000
        static let maxEntries = 100
        static let maxDocuments = 20
    }

    /// Length of the Vonage one-time code.
    static let otpLength = 6

    /// Datasets the app knows how to label. `/api/health` decides which ones are offered.
    static let datasets: [DatasetKey] = [.practice, .final]
    static let defaultDataset: DatasetKey = .practice

    /// Parallel lead-detail requests used to prefetch held schemes and build the Entry index.
    static let detailConcurrency = 4

    /// Maximum held schemes prefetched on dataset load so queue lanes classify correctly.
    static let prefetchHeldLimit = 16

    /// Minimum consecutive digits in a search query that trigger the Entry-number index.
    static let entrySearchMinDigits = 3

    /// Seconds a local toast stays on screen.
    static let toastSeconds: UInt64 = 6

    /// Exhibit letters assigned in order to held documents.
    static let exhibitLetters = Array("ABCDEFGHIJKLMNOPQRSTUVWXYZ")

    /// Zoom steps for exhibits. `1` is 100%.
    static let zoomLevels: [Double] = [0.75, 0.9, 1, 1.25, 1.5, 2]

    /// Fixed render order of the nine deterministic server checks.
    static let checkOrder: [String] = [
        "ACTOR_IN_DIRECTORY",
        "ACTOR_IN_DOCUMENTS",
        "ACTOR_NOT_ONLY_LEDGER",
        "DISCLOSURE",
        "POLICY_OR_DELEGATION",
        "ENABLING_RIGHT",
        "REVERSED_IN_LEDGER",
        "DOCS_HELD",
        "ALREADY_CLAIMED",
    ]

    /// Plain-language question each check answers.
    static let checkLabels: [String: String] = [
        "ACTOR_IN_DIRECTORY": "Actor is one staff-directory row",
        "ACTOR_IN_DOCUMENTS": "Actor has an active role in held documents",
        "ACTOR_NOT_ONLY_LEDGER": "Actor is not named by the ledger alone",
        "DISCLOSURE": "No dated disclosure clears it",
        "POLICY_OR_DELEGATION": "No policy or delegation exempts it",
        "ENABLING_RIGHT": "Actor held the enabling right",
        "REVERSED_IN_LEDGER": "Not voided or reversed in ledger",
        "DOCS_HELD": "Held documents back the entries",
        "ALREADY_CLAIMED": "No standing claim duplicates it",
    ]

    /// One logical group of checks in the checks table.
    struct CheckGroup: Identifiable, Sendable {
        let id: String
        let label: String
        let codes: [String]
    }

    static let checkGroups: [CheckGroup] = [
        CheckGroup(id: "attr", label: "Attribution",
                   codes: ["ACTOR_IN_DIRECTORY", "ACTOR_IN_DOCUMENTS", "ACTOR_NOT_ONLY_LEDGER"]),
        CheckGroup(id: "exempt", label: "Exemptions",
                   codes: ["DISCLOSURE", "POLICY_OR_DELEGATION", "ENABLING_RIGHT"]),
        CheckGroup(id: "ledger", label: "Ledger and evidence",
                   codes: ["REVERSED_IN_LEDGER", "DOCS_HELD", "ALREADY_CLAIMED"]),
    ]

    /// A `fail` on any of these shows the red warning and needs an explicit operator override.
    static let blockingChecks: Set<String> = [
        "ACTOR_IN_DOCUMENTS",
        "POLICY_OR_DELEGATION",
        "DISCLOSURE",
        "ALREADY_CLAIMED",
    ]

    /// Returns the label for a check code, or the raw code when the server sent a new one.
    static func checkLabel(_ code: String) -> String {
        checkLabels[code] ?? code
    }
}

extension DatasetKey {
    /// Short operator-facing label.
    nonisolated var label: String {
        switch self {
        case .practice: "Practice"
        case .final: "Final"
        }
    }

    /// Company name shown under the dataset switcher.
    nonisolated var company: String {
        switch self {
        case .practice: "Anron Manufacturing, Inc."
        case .final: "Final company"
        }
    }
}
