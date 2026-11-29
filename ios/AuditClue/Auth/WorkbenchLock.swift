// Local access to an already verified Google session. Only LocalAuthentication can enable
// biometric unlock or release a locked workbench. Each account owns its enrollment decision.
import CryptoKit
import Foundation
import LocalAuthentication
import Observation

/// Biometric hardware available for this device. Some iPads offer Touch ID.
enum BiometricMethod {
    case face, touch
    var name: String { self == .face ? "Face ID" : "Touch ID" }
    var icon: String { self == .face ? "faceid" : "touchid" }
}

/// The system evaluator and the test evaluator expose the same cancellation boundary.
@MainActor
protocol LocalBiometrics {
    var method: BiometricMethod? { get }
    /// Challenges the enrolled user and throws if the system does not verify them.
    func verify(reason: String) async throws
    /// Invalidates the active system challenge when its account or scene changes.
    func cancel()
}

/// A fresh LAContext challenges the enrolled user on every enable or unlock.
@MainActor
final class SystemBiometrics: LocalBiometrics {
    private var active: LAContext?

    var method: BiometricMethod? {
        let context = LAContext()
        guard context.canEvaluatePolicy(.deviceOwnerAuthenticationWithBiometrics, error: nil) else { return nil }
        switch context.biometryType {
        case .faceID: return .face
        case .touchID: return .touch
        default: return nil
        }
    }

    /// Checks biometrics without substituting device passcode for the requested biometric factor.
    func verify(reason: String) async throws {
        let context = LAContext()
        context.localizedFallbackTitle = ""
        active = context
        defer {
            context.invalidate()
            if active === context { active = nil }
        }
        guard try await context.evaluatePolicy(.deviceOwnerAuthenticationWithBiometrics, localizedReason: reason) else {
            throw LAError(.authenticationFailed)
        }
    }

    /// Invalidates an outstanding system prompt on account changes or backgrounding.
    func cancel() { active?.invalidate() }
}

@MainActor
@Observable
final class WorkbenchLock {
    enum Gate { case open, offer, locked, unlocked }
    private(set) var gate = Gate.locked
    private(set) var enabled = false
    private(set) var verifying = false
    private(set) var message: String?
    private(set) var method = BiometricMethod.face
    private(set) var available = false
    private var preferenceKey: String?
    private var attempt = UUID()
    private let evaluator: any LocalBiometrics
    private let defaults: UserDefaults

    /// Creates a device gate; tests can supply deterministic biometric outcomes.
    init(evaluator: any LocalBiometrics = SystemBiometrics(), defaults: UserDefaults = .standard) {
        self.evaluator = evaluator
        self.defaults = defaults
    }

    /// Binds the decision to the identity confirmed by the server before exposing the workbench.
    func begin(account: String, freshGoogleSignIn: Bool) {
        clear()
        let identity = account.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let digest = SHA256.hash(data: Data(identity.utf8)).map { String(format: "%02x", $0) }.joined()
        let key = "auditclue.biometrics." + digest
        preferenceKey = key
        let choice = defaults.string(forKey: key)
        refreshAvailability()
        enabled = choice == "Face ID" || choice == "Touch ID"
        if enabled {
            method = choice == "Touch ID" ? .touch : .face
            gate = freshGoogleSignIn ? .open : .locked
        } else {
            gate = freshGoogleSignIn && choice == nil && available ? .offer : .open
        }
    }

    /// Rechecks device availability when the account sheet opens after a system setting changes.
    func refreshAvailability() {
        let current = evaluator.method
        available = current != nil
        if let current { method = current }
    }

    /// Clears access immediately and drops stale evaluation completions.
    func clear() {
        invalidateAttempt()
        preferenceKey = nil
        enabled = false
        gate = .locked
    }

    /// Locks an enrolled session and cancels enrollment that was interrupted by backgrounding.
    func lock() {
        invalidateAttempt()
        if enabled { gate = .locked }
    }

    /// Declines the first-run offer or disables local unlock for the current account.
    func disable() {
        guard gate == .open || gate == .offer, let preferenceKey else { return }
        invalidateAttempt()
        enabled = false
        defaults.set("off", forKey: preferenceKey)
        gate = .open
    }

    /// Verifies the user before enabling local unlock or opening a previously locked session.
    func verify() async {
        guard let key = preferenceKey, !verifying else { return }
        let unlocking = gate == .locked
        guard unlocking ? enabled : !enabled else { return }
        refreshAvailability()
        guard available else {
            message = "\(method.name) is unavailable. Check this device’s biometric settings or use a different account."
            return
        }
        let id = UUID()
        attempt = id
        verifying = true
        message = nil
        do {
            try await evaluator.verify(reason: unlocking ? "Unlock your Audit Clue workbench." : "Enable biometric unlock for your Audit Clue workbench.")
            guard id == attempt, key == preferenceKey else { return }
            defaults.set(method.name, forKey: key)
            enabled = true
            if unlocking {
                gate = .unlocked
                try? await Task.sleep(for: .milliseconds(350))
                guard id == attempt else { return }
            }
            gate = .open
            verifying = false
        } catch {
            guard id == attempt else { return }
            verifying = false
            let code = (error as? LAError)?.code
            if code == .userCancel || code == .appCancel || code == .systemCancel { return }
            message = code == .biometryLockout
                ? "\(method.name) is locked. Unlock this device with your passcode, then try again."
                : "\(method.name) could not verify you. Try again."
        }
    }

    /// Supersedes both the running LAContext and delayed success transitions.
    private func invalidateAttempt() {
        attempt = UUID()
        evaluator.cancel()
        verifying = false
        message = nil
    }
}
