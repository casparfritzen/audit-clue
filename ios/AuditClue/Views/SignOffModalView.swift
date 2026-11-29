// SignOffModalView.swift
// Three-step sign-off for 1..10 drafts per Vonage SMS, ported from
// `frontend/src/components/SignOffModal.tsx`:
//   Step 1  Frozen batch summary + Factor 1 operator passphrase -> POST /accuse/start-2fa.
//   Step 2  Destination hint, channel, live expiry countdown + 6-digit OTP -> POST /accuse/confirm.
//   Step 3  Per-draft server receipts, or an explicit delivery-unknown state with reconciliation
//           against GET /accusations.
// The OTP is never displayed. No receipt is invented on a timeout. On Final a recorded receipt
// reads "Filed (pending)".

import SwiftUI

/// The 3-step 2FA sign-off sheet.
struct SignOffModalView: View {
    @Environment(WorkbenchStore.self) private var store
    @Environment(TrayStore.self) private var tray
    @Environment(EvidenceWorkspace.self) private var workspace
    @Environment(WorkbenchUIState.self) private var ui
    @Environment(\.dismiss) private var dismiss

    let dataset: DatasetKey
    let batch: [TrayDraft]

    private enum Step { case review, otp, receipts }

    @State private var step: Step = .review
    @State private var passphrase = ""
    @State private var code = ""
    @State private var busy = false
    @State private var error: String?
    @State private var fieldErrors: [DraftFieldError] = []
    @State private var challenge: Start2faResponse?
    @State private var result: ReceiptBatch?
    @State private var noAnswer = false
    @State private var now = Date.now
    @State private var reconcile: Loadable<AccusationsResponse> = .idle
    @FocusState private var focused: Bool

    private var localDrafts: [AccusationDraft] { batch.map(\.draft) }
    private var frozenDrafts: [AccusationDraft] { challenge?.drafts.isEmpty == false ? challenge!.drafts : localDrafts }

    /// Rechecks the frozen selection and active case at each network boundary.
    private var canSend: Bool {
        let current = tray.drafts(for: dataset)
        guard !workspace.isImported, dataset == .practice, store.dataset == dataset, !store.accuseLocked,
              !batch.isEmpty, current.count == batch.count else { return false }
        return zip(current, batch).allSatisfy { item, reviewed in
            item.id == reviewed.id && item.draft == reviewed.draft && item.overridden == reviewed.overridden
                && !item.requiresReconciliation
        }
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    header
                    if step != .receipts && !canSend && !busy {
                        Banner(tone: .warn, title: "Sign-off unavailable", detail: "Reopen the tray for the active case to review its current drafts.")
                    } else {
                        switch step {
                        case .review: reviewStep
                        case .otp: otpStep
                        case .receipts: receiptsStep
                        }
                    }
                    if let error {
                        Banner(tone: .bad, title: error)
                    }
                }
                .padding(20)
            }
            .background(Theme.paper)
            .navigationTitle("Sign-off")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    if step != .receipts { Button("Cancel") { dismiss() }.disabled(busy) }
                }
            }
            .interactiveDismissDisabled(busy)
            .onDisappear { if step == .receipts { showClaims() } }
        }
    }

    // MARK: Header

    private var header: some View {
        let number = step == .review ? 1 : step == .otp ? 2 : 3
        let title = switch step {
        case .review: "Review the batch"
        case .otp: "Enter the SMS code"
        case .receipts: "Receipts"
        }
        return VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 4) {
                ForEach(1...3, id: \.self) { index in
                    Capsule().fill(index <= number ? Theme.ink : Theme.line).frame(height: 4)
                }
            }
            .accessibilityLabel("Step \(number) of 3")
            Text(title).font(Theme.title(28)).foregroundStyle(Theme.ink).accessibilityAddTraits(.isHeader)
        }
    }

    // MARK: Step 1

    private var reviewStep: some View {
        VStack(alignment: .leading, spacing: 12) {
            ForEach(Array(batch.enumerated()), id: \.element.id) { index, item in
                VStack(alignment: .leading, spacing: 4) {
                    HStack(alignment: .firstTextBaseline, spacing: 6) {
                        Text(item.draft.name).font(Theme.ui(16, weight: .semibold)).foregroundStyle(Theme.ink)
                        Text("#\(item.draft.employeeId)").font(Theme.mono(13)).foregroundStyle(Theme.ink2)
                    }
                    Text("\(item.leadTitle) · \(Format.plural(item.draft.transactionIds.count, "entry", "entries")) · \(Format.plural(item.draft.documentIds.count, "document"))")
                        .font(Theme.ui(13)).foregroundStyle(Theme.ink2)
                    if !item.overridden.isEmpty {
                        Text("Overrides failed check: \(item.overridden.joined(separator: ", "))")
                            .font(Theme.ui(13)).foregroundStyle(Theme.bad)
                    }
                    ForEach(Array(fieldErrors.filter { $0.index == index }.enumerated()), id: \.offset) { _, fieldError in
                        Text("422 · \(fieldError.field): \(fieldError.message)").font(Theme.ui(13)).foregroundStyle(Theme.bad)
                    }
                }
                .padding(12)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(Theme.surfaceSubtle, in: RoundedRectangle(cornerRadius: 8))
            }
            let unindexed = fieldErrors.filter { $0.index < 0 || $0.index >= batch.count }
            ForEach(Array(unindexed.enumerated()), id: \.offset) { _, fieldError in
                Text("422 · \(fieldError.field): \(fieldError.message)").font(Theme.ui(13)).foregroundStyle(Theme.bad)
            }

            VStack(alignment: .leading, spacing: 6) {
                Text("Signing passphrase").font(Theme.ui(14, weight: .semibold)).foregroundStyle(Theme.ink)
                SecureField("Passphrase", text: $passphrase)
                    .textContentType(.password)
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()
                    .focused($focused)
                    .submitLabel(.send)
                    .onSubmit { Task { await submitPassphrase() } }
                    .padding(12)
                    .frame(minHeight: 44)
                    .background(Theme.surfaceSubtle, in: RoundedRectangle(cornerRadius: 8))
                    .overlay(RoundedRectangle(cornerRadius: 8).stroke(Theme.cardBorder))
                Text("Factor 2 is a one-time SMS code. The server sends it after the passphrase passes.")
                    .font(Theme.ui(13)).foregroundStyle(Theme.ink3)
            }
            Button { Task { await submitPassphrase() } } label: {
                Text(busy ? "Sending code…" : "Send SMS code").frame(maxWidth: .infinity)
            }
                .buttonStyle(PrimaryButtonStyle())
                .disabled(busy || passphrase.trimmingCharacters(in: .whitespaces).isEmpty)
        }
        .onAppear { focused = false }
    }

    // MARK: Step 2

    private var expired: Bool {
        guard let challenge, let remaining = Format.secondsUntil(challenge.expiresAt, now: now) else { return false }
        return remaining <= 0
    }

    @ViewBuilder
    private var otpStep: some View {
        if let challenge {
            VStack(alignment: .leading, spacing: 12) {
                Group {
                    let remaining = Format.secondsUntil(challenge.expiresAt, now: now)
                    let countdown = remaining.map { $0 <= 0 ? " (expired)" : " (\($0) s left)" } ?? ""
                    Text("A code was sent to \(challenge.destinationHint) via \(channelLabel(challenge.channel)). It expires at \(Format.clockSeconds(challenge.expiresAt))\(countdown) and signs all \(Format.plural(frozenDrafts.count, "draft")).")
                        .font(Theme.ui(15)).foregroundStyle(Theme.inkBody)
                        .fixedSize(horizontal: false, vertical: true)
                }
                if challenge.channel == .sandbox {
                    Banner(tone: .warn, title: "Sandbox channel",
                           detail: "The code is written to the server log only. This screen never shows a code.")
                }
                ZStack {
                    TextField("SMS code", text: $code)
                        .keyboardType(.numberPad).textContentType(.oneTimeCode)
                        .focused($focused).disabled(expired || busy)
                        .foregroundStyle(.clear).tint(.clear)
                        .frame(maxWidth: .infinity, minHeight: 56)
                        .accessibilityLabel("Six-digit SMS code")
                        .onChange(of: code) { _, value in
                            code = String(value.filter { "0123456789".contains($0) }.prefix(Config.otpLength))
                        }
                    HStack(spacing: 6) {
                        ForEach(0..<Config.otpLength, id: \.self) { index in
                            let digits = Array(code)
                            Text(index < digits.count ? String(digits[index]) : "")
                                .font(Theme.mono(24)).frame(maxWidth: .infinity, minHeight: 56)
                                .background(Theme.surfaceSubtle, in: RoundedRectangle(cornerRadius: 10))
                                .overlay(RoundedRectangle(cornerRadius: 10)
                                    .strokeBorder(index == digits.count && focused ? Theme.roseInk : Theme.cardBorder))
                        }
                    }.allowsHitTesting(false).accessibilityHidden(true)
                }
                if expired {
                    Banner(tone: .warn, title: "The code expired. Nothing was submitted.",
                           actionLabel: "Back to step 1") {
                        self.challenge = nil
                        error = nil
                        step = .review
                    }
                }
                if busy {
                    Label("Submitting to Cortea (timeout 90 s). Keep this screen open.", systemImage: "hourglass")
                        .font(Theme.ui(14)).foregroundStyle(Theme.ink2)
                }
                Button { Task { await submitCode() } } label: {
                    Text(busy ? "Sending…" : "Sign and send").frame(maxWidth: .infinity)
                }
                    .buttonStyle(PrimaryButtonStyle())
                    .disabled(busy || code.count != Config.otpLength || expired)
            }
            .onAppear { focused = true }
            .task {
                while !Task.isCancelled {
                    now = .now
                    guard !expired else { return }
                    try? await Task.sleep(for: .seconds(1))
                }
            }
        }
    }

    /// Names the delivery channel reported by the challenge, including the sandbox channel.
    private func channelLabel(_ channel: TwoFactorChannel) -> String {
        switch channel {
        case .sms: "SMS"
        case .sandbox: "sandbox"
        case .unknown: "an unknown channel"
        }
    }

    // MARK: Step 3

    @ViewBuilder
    private var receiptsStep: some View {
        let hasUnknown = noAnswer || result?.rows.contains {
            $0.resolution.outcome == .deliveryUnknown || $0.resolution.outcome == .unknown
        } == true
        VStack(alignment: .leading, spacing: 12) {
            if noAnswer {
                Banner(tone: .warn, title: "Delivery unknown — the submission got no answer",
                       detail: "No receipt arrived, so none is shown. Cortea may have recorded some or all of the \(Format.plural(frozenDrafts.count, "draft")). Reconcile standing claims before any resend. The drafts stay in the tray.")
                ForEach(Array(frozenDrafts.enumerated()), id: \.offset) { _, draft in
                    receiptCard(name: draft.name, employeeId: draft.employeeId,
                                semantic: Semantics.receipt(.deliveryUnknown, dataset: dataset),
                                message: "No accusation ID · — of \(draft.transactionIds.count) entries matched",
                                reconcileFor: draft)
                }
            } else if let result {
                if let notice = result.notice { Banner(tone: .warn, title: "Unassigned receipts", detail: notice) }
                ForEach(result.rows) { row in
                    let outcome = row.resolution.outcome
                    let uncertain = outcome == .deliveryUnknown || outcome == .unknown
                    let draft = uncertain ? batch.first { $0.id == row.id }?.draft : nil
                    receiptCard(name: row.name, employeeId: row.employeeId,
                                semantic: Semantics.receipt(outcome, dataset: dataset),
                                message: receiptDetail(row.resolution), reconcileFor: draft)
                }
            }

            if hasUnknown || reconcile.value != nil {
                HStack(spacing: 8) {
                    Button(reconcile.isLoading ? "Reconciling…" : "Reconcile standing claims") {
                        Task { await runReconcile() }
                    }
                    .buttonStyle(PrimaryButtonStyle())
                    .disabled(reconcile.isLoading)
                }
                if let message = reconcile.errorMessage {
                    Text("Reconcile failed: \(message)").font(Theme.ui(13)).foregroundStyle(Theme.bad)
                } else if let data = reconcile.value {
                    Text("Cortea lists \(Format.plural(data.claims.count, "standing claim")) · fetched \(Format.clockSeconds(data.fetchedAt))")
                        .font(Theme.ui(13)).foregroundStyle(Theme.ink2)
                }
            }
            Button { showClaims(); dismiss() } label: { Text("Done").frame(maxWidth: .infinity) }.buttonStyle(PrimaryButtonStyle())
        }
    }

    /// Displays receipt fields only when one server receipt matches the frozen draft.
    private func receiptDetail(_ resolution: ReceiptBatch.Resolution) -> String {
        if case .receipt(let receipt) = resolution {
            return "\(receipt.message)\n\(receipt.accusationId ?? "No accusation ID") · \(receipt.entriesMatched.map(String.init) ?? "—") of \(receipt.entriesCited.map(String.init) ?? "—") entries matched"
        }
        return resolution.issue ?? "Reconcile standing claims."
    }

    /// Returns to the claims segment when the operator finishes reviewing receipts.
    private func showClaims() {
        ui.workbenchTab = .signOff
        ui.claimToReveal = nil
        ui.showClaims = true
        ui.compactColumn = .sidebar
    }

    /// Shows one submitted employee’s outcome and offers a claim comparison when delivery is uncertain.
    private func receiptCard(name: String, employeeId: String, semantic: Semantic, message: String,
                             reconcileFor draft: AccusationDraft?) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(alignment: .firstTextBaseline, spacing: 6) {
                Text(name).font(Theme.ui(16, weight: .semibold)).foregroundStyle(Theme.ink)
                Text("#\(employeeId)").font(Theme.mono(13)).foregroundStyle(Theme.ink2)
                Spacer()
                StatusBadge(semantic: semantic)
            }
            Text(message).font(Theme.ui(13)).foregroundStyle(Theme.inkBody)
                .fixedSize(horizontal: false, vertical: true)
            if let draft { reconcileNote(draft) }
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Theme.surfaceSubtle, in: RoundedRectangle(cornerRadius: 8))
        .overlay(alignment: .leading) { Rectangle().fill(Theme.color(semantic.tone)).frame(width: 3) }
    }

    /// Interprets a fresh claims response against the draft’s employee, entries and documents.
    @ViewBuilder
    private func reconcileNote(_ draft: AccusationDraft) -> some View {
        if case .loaded(let data) = reconcile {
            switch StandingClaimMatch.find(draft, in: data.claims) {
            case .exact(let claim):
                HStack(spacing: 6) {
                    Text("Found in standing claims: \(claim.accusationId)").font(Theme.ui(13)).foregroundStyle(Theme.ink2)
                    StatusBadge(semantic: Semantics.claim(claim.status, dataset: dataset))
                }
            case .ambiguous:
                Text("Standing claims could not uniquely identify this draft. Review its entries and documents before retrying.")
                    .font(Theme.ui(13)).foregroundStyle(Theme.warn)
            case .absent:
                Text("No matching standing claim as of \(Format.clockSeconds(data.fetchedAt)).")
                    .font(Theme.ui(13)).foregroundStyle(Theme.ink2)
            }
        } else {
            Text("Not reconciled yet.").font(Theme.ui(13)).foregroundStyle(Theme.ink3)
        }
    }

    // MARK: Actions

    /// Requests an SMS challenge and verifies any drafts returned by the server against the reviewed batch.
    private func submitPassphrase() async {
        guard canSend, !busy, !passphrase.trimmingCharacters(in: .whitespaces).isEmpty else { return }
        busy = true
        error = nil
        fieldErrors = []
        let scope = tray.scope
        defer { busy = false }
        do {
            let response = try await store.client.start2fa(
                dataset, body: Start2faRequest(operatorPassphrase: passphrase, drafts: localDrafts))
            guard canSend, tray.scope == scope else { return }
            guard response.drafts.isEmpty || response.drafts == localDrafts else {
                self.error = "The server returned different drafts for this code. Reopen the tray and review the batch."
                return
            }
            challenge = response
            passphrase = ""
            code = ""
            step = .otp
        } catch {
            switch error.status {
            case 401: self.error = "Passphrase rejected (401 bad_passphrase). No code was sent."
            case 403: self.error = "Accusations are locked on the server (403 accusation_locked). No code was sent."
            case 422:
                if case .http(_, _, _, let body) = error { fieldErrors = APIClient.fieldErrors(body) }
                self.error = fieldErrors.isEmpty
                    ? "The server rejected the batch (422). No code was sent."
                    : "The server rejected \(Format.plural(fieldErrors.count, "field")) (422). No code was sent."
            default:
                self.error = error.isTransport ? "\(error.message). No code is confirmed as sent." : error.message
            }
        }
    }

    /// Saves an interruption marker before sending the code, then applies verified receipts to the same account’s tray.
    private func submitCode() async {
        guard canSend, !busy, let challenge, code.count == Config.otpLength,
              (Format.secondsUntil(challenge.expiresAt, now: .now) ?? 0) > 0 else { return }
        busy = true
        error = nil
        defer { busy = false }
        let draftIds = batch.map(\.id)
        let scope = tray.scope
        guard tray.markDeliveryUnknown(dataset, draftIds: draftIds) else {
            error = "The device could not save this submission attempt. No confirmation was sent."
            tray.clearDeliveryWarning(dataset, draftIds: draftIds)
            return
        }
        do {
            let response = try await store.client.confirm(dataset, body: ConfirmRequest(requestId: challenge.requestId, code: code))
            guard tray.scope == scope else { return }
            guard response.verified else {
                tray.clearDeliveryWarning(dataset, draftIds: draftIds)
                error = "Code not verified. Nothing was submitted to Cortea. Check the code and try again."
                code = ""
                return
            }
            result = tray.applyReceipts(dataset, submitted: batch, receipts: response.receipts)
            step = .receipts
            settle()
        } catch {
            guard tray.scope == scope else { return }
            if let status = error.status, [401, 403, 422].contains(status) {
                tray.clearDeliveryWarning(dataset, draftIds: draftIds)
                self.error = error.message
            } else {
                noAnswer = true
                step = .receipts
                tray.markDeliveryUnknown(dataset, draftIds: draftIds)
                settle()
            }
        }
    }

    /// Fetches standing claims for the submitted dataset so uncertain drafts can be compared.
    private func runReconcile() async {
        reconcile = reconcile.reloading()
        do {
            reconcile = .loaded(try await store.client.accusations(dataset))
            settle()
        } catch {
            reconcile = .failure(error, previous: reconcile.value)
        }
    }

    /// Refreshes schemes, usage and standing claims if the submitted dataset is still active.
    private func settle() {
        guard store.dataset == dataset else { return }
        store.refreshAll()
        Task { await store.refreshClaims() }
    }
}
