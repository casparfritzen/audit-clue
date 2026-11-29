// KeychainTokenStore.swift
// Storage for the auth session token. `TokenStore` is the seam that tests replace with an
// in-memory fake. `KeychainTokenStore` keeps the token as one `kSecClassGenericPassword` item
// with `kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly`: it never syncs to iCloud, never
// moves to another device in a backup, and never touches `UserDefaults` or logs.

import Foundation
import Security

/// Keychain failures, with the raw `OSStatus` for diagnosis.
nonisolated enum KeychainError: Error, Equatable, Sendable {
    /// A Security framework call returned an unexpected status.
    case unexpectedStatus(OSStatus)
    /// The stored item is not UTF-8 text.
    case unreadableData
}

/// Reads, writes and deletes the one session token.
nonisolated protocol TokenStore: Sendable {
    /// Returns the stored token, or nil when none is stored.
    func read() throws -> String?
    /// Stores `token`, replacing any previous token.
    func save(_ token: String) throws
    /// Deletes the stored token. Deleting when nothing is stored is not an error.
    func delete() throws
}

/// `TokenStore` backed by the iOS Keychain.
nonisolated struct KeychainTokenStore: TokenStore {
    /// Keychain service attribute (`kSecAttrService`).
    let service: String
    /// Keychain account attribute (`kSecAttrAccount`).
    let account: String

    /// Creates a store for one service and account. Defaults come from `Config.Auth`.
    init(service: String = Config.Auth.keychainService, account: String = Config.Auth.keychainAccount) {
        self.service = service
        self.account = account
    }

    /// Query that identifies the one item of this store.
    private var baseQuery: [String: Any] {
        [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
        ]
    }

    func read() throws -> String? {
        var query = baseQuery
        query[kSecReturnData as String] = true
        query[kSecMatchLimit as String] = kSecMatchLimitOne
        var result: CFTypeRef?
        let status = SecItemCopyMatching(query as CFDictionary, &result)
        if status == errSecItemNotFound { return nil }
        guard status == errSecSuccess else { throw KeychainError.unexpectedStatus(status) }
        guard let data = result as? Data, let token = String(data: data, encoding: .utf8) else {
            throw KeychainError.unreadableData
        }
        return token
    }

    func save(_ token: String) throws {
        // Delete first so the new item always carries the device-only accessibility class.
        try delete()
        var attributes = baseQuery
        attributes[kSecValueData as String] = Data(token.utf8)
        attributes[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
        let status = SecItemAdd(attributes as CFDictionary, nil)
        guard status == errSecSuccess else { throw KeychainError.unexpectedStatus(status) }
    }

    func delete() throws {
        let status = SecItemDelete(baseQuery as CFDictionary)
        guard status == errSecSuccess || status == errSecItemNotFound else {
            throw KeychainError.unexpectedStatus(status)
        }
    }
}
