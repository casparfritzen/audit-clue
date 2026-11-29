// Local biometric state machine with isolated preferences and injected authentication outcomes.
import Foundation
import LocalAuthentication
import Testing
@testable import AuditClue

@MainActor
private final class TestBiometrics: LocalBiometrics {
    var method: BiometricMethod? = .face
    var failure: LAError.Code?
    var duringEvaluation: (() -> Void)?
    private(set) var requests = 0

    /// Delivers one controlled system decision, optionally after a lifecycle change.
    func verify(reason: String) async throws {
        requests += 1
        duringEvaluation?()
        if let failure { throw LAError(failure) }
    }

    /// Leaves the injected response pending so tests can deliver it after cancellation.
    func cancel() {}
}

@MainActor
@Suite("Biometric workbench access")
struct WorkbenchLockTests {
    /// Keeps each preference round-trip independent of the test host's real device settings.
    private func fixture() -> (WorkbenchLock, TestBiometrics, UserDefaults) {
        let evaluator = TestBiometrics()
        let defaults = UserDefaults(suiteName: "workbench-lock-tests.\(UUID().uuidString)")!
        return (WorkbenchLock(evaluator: evaluator, defaults: defaults), evaluator, defaults)
    }

    /// Exercises first enrollment, relaunch, a rejected scan and a successful retry.
    @Test func enrollmentAndReentry() async {
        let (first, evaluator, defaults) = fixture()
        first.begin(account: "one@example.test", freshGoogleSignIn: true)
        #expect(first.gate == .offer)
        await first.verify()
        #expect(first.enabled && first.gate == .open)
        first.lock()
        first.disable() // A stale account-toggle event must never reopen a locked session.
        #expect(first.enabled && first.gate == .locked)
        let returning = WorkbenchLock(evaluator: evaluator, defaults: defaults)
        returning.begin(account: "ONE@example.test", freshGoogleSignIn: false)
        #expect(returning.gate == .locked)
        evaluator.failure = .authenticationFailed
        await returning.verify()
        #expect(returning.gate == .locked)
        #expect(returning.message != nil)
        evaluator.failure = nil
        await returning.verify()
        #expect(returning.gate == .open)
        #expect(evaluator.requests == 3)
    }

    /// Checks that cancellation and backgrounding cannot silently enable device unlock.
    @Test func localFailureCannotEnableUnlock() async {
        let (lock, evaluator, _) = fixture()
        lock.begin(account: "one@example.test", freshGoogleSignIn: true)
        evaluator.failure = .userCancel
        await lock.verify()
        #expect(!lock.enabled && lock.gate == .offer && lock.message == nil)
        evaluator.failure = nil
        evaluator.duringEvaluation = { lock.lock() }
        await lock.verify()
        #expect(!lock.enabled && lock.gate == .offer)
    }

    /// Completes an old challenge after switching users and checks the new account’s gate.
    @Test func returningChallengeCannotCompleteAfterAccountChange() async {
        let (lock, evaluator, _) = fixture()
        lock.begin(account: "one@example.test", freshGoogleSignIn: true)
        await lock.verify()
        lock.lock()
        evaluator.duringEvaluation = { lock.begin(account: "two@example.test", freshGoogleSignIn: true) }
        await lock.verify()
        #expect(lock.gate == .offer && !lock.enabled)
        lock.clear()
        #expect(lock.gate == .locked)
    }

    /// Preserves an existing lock when biometric hardware becomes unavailable.
    @Test func unavailableHardwareCannotUnlockAnEnrolledAccount() async {
        let (lock, evaluator, _) = fixture()
        evaluator.method = .touch
        lock.begin(account: "one@example.test", freshGoogleSignIn: true)
        #expect(lock.method == .touch)
        await lock.verify()
        evaluator.method = nil
        lock.begin(account: "one@example.test", freshGoogleSignIn: false)
        await lock.verify()
        #expect(lock.gate == .locked && lock.message != nil)
        #expect(evaluator.requests == 1)
        lock.begin(account: "two@example.test", freshGoogleSignIn: true)
        #expect(lock.gate == .open && !lock.enabled)
    }

    /// Checks that declining the offer persists only for the account that declined it.
    @Test func optingOutRemainsLocalToTheAccount() {
        let (lock, _, _) = fixture()
        lock.begin(account: "one@example.test", freshGoogleSignIn: true)
        lock.disable()
        lock.lock()
        #expect(lock.gate == .open)
        lock.begin(account: "one@example.test", freshGoogleSignIn: true)
        #expect(lock.gate == .open)
        lock.begin(account: "two@example.test", freshGoogleSignIn: true)
        #expect(lock.gate == .offer)
    }
}
