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
    @State private var result: ConfirmResponse?
    @State private var noAnswer = false
    @State private var reconcile: Loadable<AccusationsResponse> = .idle
    @FocusState private var focused: Bool

    private var localDrafts: [AccusationDraft] { batch.map(\.draft) }
    private var frozenDrafts: [AccusationDraft] { challenge?.drafts.isEmpty == false ? challenge!.drafts : localDrafts }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    header
                    switch step {
                    case .review: reviewStep
                    case .otp: otpStep
                    case .receipts: receiptsStep
                    }
                    if let error {
                        Banner(tone: .bad, title: error)
                    }
                }
                .padding(20)
            }
            .background(Theme.paper)
            .navigationTitle("Sign-off · \(dataset.label)")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button(step == .receipts ? "Done" : "Cancel") { dismiss() }.disabled(busy)
                }
                ToolbarItem(placement: .confirmationAction) { primaryButton }
            }
            .interactiveDismissDisabled(busy)
        }
    }

    // MARK: Header

    private var header: some View {
        let number = step == .review ? 1 : step == .otp ? 2 : 3
        let title = switch step {
        case .review: "Confirm \(Format.plural(localDrafts.count, "accusation"))"
        case .otp: "Enter the SMS code"
        case .receipts: "Receipts"
        }
        return VStack(alignment: .leading, spacing: 8) {
            Text("Step \(number) of 3").font(.system(size: 13, weight: .medium)).foregroundStyle(Theme.ink3)
            Text(title).font(.system(size: 24, weight: .bold)).foregroundStyle(Theme.ink)
            HStack(spacing: 4) {
                ForEach(1...3, id: \.self) { index in
                    Capsule().fill(index <= number ? Theme.ink : Theme.line).frame(height: 4)
                }
            }
            .accessibilityHidden(true)
        }
    }

    @ViewBuilder
    private var primaryButton: some View {
        switch step {
        case .review:
            Button(busy ? "Sending code…" : "Send code") { Task { await submitPassphrase() } }
                .disabled(busy || passphrase.trimmingCharacters(in: .whitespaces).isEmpty)
        case .otp:
            Button(busy ? "Sending…" : "Confirm and send") { Task { await submitCode() } }
                .disabled(busy || code.count != Config.otpLength || expired)
        case .receipts:
            EmptyView()
        }
    }

    // MARK: Step 1

    private var reviewStep: some View {
        VStack(alignment: .leading, spacing: 12) {
            ForEach(Array(batch.enumerated()), id: \.element.id) { index, item in
                VStack(alignment: .leading, spacing: 4) {
                    HStack(alignment: .firstTextBaseline, spacing: 6) {
                        Text(item.draft.name).font(.system(size: 16, weight: .semibold)).foregroundStyle(Theme.ink)
                        Text("#\(item.draft.employeeId)").font(Theme.mono(13)).foregroundStyle(Theme.ink2)
                    }
                    Text("\(item.leadTitle) · \(Format.plural(item.draft.transactionIds.count, "entry", "entries")) · \(Format.plural(item.draft.documentIds.count, "document"))")
                        .font(.system(size: 13)).foregroundStyle(Theme.ink2)
                    if !item.overridden.isEmpty {
                        Text("Overrides failed check: \(item.overridden.joined(separator: ", "))")
                            .font(.system(size: 13)).foregroundStyle(Theme.bad)
                    }
                    ForEach(Array(fieldErrors.filter { $0.index == index }.enumerated()), id: \.offset) { _, fieldError in
                        Text("422 · \(fieldError.field): \(fieldError.message)").font(.system(size: 13)).foregroundStyle(Theme.bad)
                    }
                }
                .padding(12)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(Theme.surfaceSubtle, in: RoundedRectangle(cornerRadius: 8))
            }
            let unindexed = fieldErrors.filter { $0.index < 0 || $0.index >= batch.count }
            ForEach(Array(unindexed.enumerated()), id: \.offset) { _, fieldError in
                Text("422 · \(fieldError.field): \(fieldError.message)").font(.system(size: 13)).foregroundStyle(Theme.bad)
            }

            VStack(alignment: .leading, spacing: 6) {
                Text("Factor 1 · Operator passphrase").font(.system(size: 14, weight: .semibold)).foregroundStyle(Theme.ink)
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
                    .font(.system(size: 13)).foregroundStyle(Theme.ink3)
            }
            Button(busy ? "Sending code…" : "Send code") { Task { await submitPassphrase() } }
                .buttonStyle(PrimaryButtonStyle())
                .disabled(busy || passphrase.trimmingCharacters(in: .whitespaces).isEmpty)
        }
        .onAppear { focused = true }
    }

    // MARK: Step 2

    private var expired: Bool {
        guard let challenge, let remaining = Format.secondsUntil(challenge.expiresAt, now: .now) else { return false }
        return remaining <= 0
    }

    @ViewBuilder
    private var otpStep: some View {
        if let challenge {
            VStack(alignment: .leading, spacing: 12) {
                TimelineView(.periodic(from: .now, by: 1)) { context in
                    let remaining = Format.secondsUntil(challenge.expiresAt, now: context.date)
                    let countdown = remaining.map { $0 <= 0 ? " (expired)" : " (\($0) s left)" } ?? ""
                    Text("A code was sent to \(challenge.destinationHint) via \(channelLabel(challenge.channel)). It expires at \(Format.clockSeconds(challenge.expiresAt))\(countdown) and signs all \(Format.plural(frozenDrafts.count, "draft")).")
                        .font(.system(size: 15)).foregroundStyle(Theme.inkBody)
                        .fixedSize(horizontal: false, vertical: true)
                }
                if challenge.channel == .sandbox {
                    Banner(tone: .warn, title: "Sandbox channel",
                           detail: "The code is written to the server log only. This screen never shows a code.")
                }
                TextField(String(repeating: "0", count: Config.otpLength), text: $code)
                    .font(Theme.mono(28, weight: .semibold))
                    .keyboardType(.numberPad)
                    .textContentType(.oneTimeCode)
                    .multilineTextAlignment(.center)
                    .focused($focused)
                    .disabled(expired)
                    .padding(12)
                    .frame(minHeight: 56)
                    .background(Theme.surfaceSubtle, in: RoundedRectangle(cornerRadius: 8))
                    .overlay(RoundedRectangle(cornerRadius: 8).stroke(Theme.cardBorder))
                    .onChange(of: code) { _, value in
                        let digits = String(value.filter(\.isNumber).prefix(Config.otpLength))
                        if digits != value { code = digits }
                    }
                    .accessibilityLabel("\(Config.otpLength)-digit verification code")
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
                        .font(.system(size: 14)).foregroundStyle(Theme.ink2)
                }
                Button(busy ? "Sending…" : "Confirm and send") { Task { await submitCode() } }
                    .buttonStyle(PrimaryButtonStyle())
                    .disabled(busy || code.count != Config.otpLength || expired)
            }
            .onAppear { focused = true }
        }
    }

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
        let receipts = result?.receipts ?? []
        let hasUnknown = noAnswer || receipts.contains { $0.outcome == .deliveryUnknown }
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
            } else {
                ForEach(receipts, id: \.index) { receipt in
                    receiptCard(name: receipt.name, employeeId: receipt.employeeId,
                                semantic: Semantics.receipt(receipt.outcome, dataset: dataset),
                                message: "\(receipt.message)\n\(receipt.accusationId ?? "No accusation ID") · \(receipt.entriesMatched.map(String.init) ?? "—") of \(receipt.entriesCited.map(String.init) ?? "—") entries matched",
                                reconcileFor: receipt.outcome == .deliveryUnknown && frozenDrafts.indices.contains(receipt.index)
                                    ? frozenDrafts[receipt.index] : nil)
                }
                if receipts.isEmpty {
                    Text("The server verified the code but returned 0 receipts. Reconcile standing claims.")
                        .font(.system(size: 14)).foregroundStyle(Theme.warn)
                }
            }

            if hasUnknown || receipts.isEmpty || reconcile.value != nil {
                HStack(spacing: 8) {
                    Button(reconcile.isLoading ? "Reconciling…" : "Reconcile standing claims") {
                        Task { await runReconcile() }
                    }
                    .buttonStyle(PrimaryButtonStyle())
                    .disabled(reconcile.isLoading)
                    Button("Open standing claims") { ui.sheet = .claims }
                        .buttonStyle(SecondaryButtonStyle())
                }
                if let message = reconcile.errorMessage {
                    Text("Reconcile failed: \(message)").font(.system(size: 13)).foregroundStyle(Theme.bad)
                } else if let data = reconcile.value {
                    Text("Cortea lists \(Format.plural(data.claims.count, "standing claim")) · fetched \(Format.clockSeconds(data.fetchedAt))")
                        .font(.system(size: 13)).foregroundStyle(Theme.ink2)
                }
            }
        }
    }

    private func receiptCard(name: String, employeeId: String, semantic: Semantic, message: String,
                             reconcileFor draft: AccusationDraft?) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(alignment: .firstTextBaseline, spacing: 6) {
                Text(name).font(.system(size: 16, weight: .semibold)).foregroundStyle(Theme.ink)
                Text("#\(employeeId)").font(Theme.mono(13)).foregroundStyle(Theme.ink2)
                Spacer()
                StatusBadge(semantic: semantic)
            }
            Text(message).font(.system(size: 13)).foregroundStyle(Theme.inkBody)
                .fixedSize(horizontal: false, vertical: true)
            if let draft { reconcileNote(draft) }
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Theme.surfaceSubtle, in: RoundedRectangle(cornerRadius: 8))
        .overlay(alignment: .leading) { Rectangle().fill(Theme.color(semantic.tone)).frame(width: 3) }
    }

    @ViewBuilder
    private func reconcileNote(_ draft: AccusationDraft) -> some View {
        if let data = reconcile.value {
            if let claim = data.claims.first(where: { claim in
                claim.status != .withdrawn && claim.employeeId == draft.employeeId
                    && claim.transactionIds.contains(where: draft.transactionIds.contains)
            }) {
                HStack(spacing: 6) {
                    Text("Found in standing claims: \(claim.accusationId)").font(.system(size: 13)).foregroundStyle(Theme.ink2)
                    StatusBadge(semantic: Semantics.claim(claim.status, dataset: dataset))
                }
            } else {
                Text("Not in standing claims as of \(Format.clockSeconds(data.fetchedAt)).")
                    .font(.system(size: 13)).foregroundStyle(Theme.ink2)
            }
        } else {
            Text("Not reconciled yet.").font(.system(size: 13)).foregroundStyle(Theme.ink3)
        }
    }

    // MARK: Actions

    private func submitPassphrase() async {
        guard !busy, !passphrase.trimmingCharacters(in: .whitespaces).isEmpty else { return }
        busy = true
        error = nil
        fieldErrors = []
        defer { busy = false }
        do {
            let response = try await store.client.start2fa(
                dataset, body: Start2faRequest(operatorPassphrase: passphrase, drafts: localDrafts))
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

    private func submitCode() async {
        guard !busy, let challenge, code.count == Config.otpLength, !expired else { return }
        busy = true
        error = nil
        defer { busy = false }
        let draftIds = batch.map(\.id)
        do {
            let response = try await store.client.confirm(dataset, body: ConfirmRequest(requestId: challenge.requestId, code: code))
            guard response.verified else {
                error = "Code not verified. Nothing was submitted to Cortea. Check the code and try again."
                code = ""
                return
            }
            result = response
            step = .receipts
            tray.applyReceipts(dataset, batchDraftIds: draftIds, receipts: response.receipts)
            settle()
        } catch {
            if case .deliveryUnknown = error {
                noAnswer = true
                step = .receipts
                tray.markDeliveryUnknown(dataset, draftIds: draftIds)
                settle()
            } else {
                self.error = "\(error.message). Nothing is confirmed as submitted."
            }
        }
    }

    private func runReconcile() async {
        reconcile = reconcile.reloading()
        do {
            reconcile = .loaded(try await store.client.accusations(dataset))
            settle()
        } catch {
            reconcile = .failure(error, previous: reconcile.value)
        }
    }

    private func settle() {
        guard store.dataset == dataset else { return }
        store.refreshAll()
        Task { await store.refreshClaims() }
    }
}
