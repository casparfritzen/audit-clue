// WorkbenchStore.swift
// Server-backed workbench state, ported from `frontend/src/state/useWorkbench.ts`:
// dataset switching, health, overview, scheme queue, selected scheme, single-entry PBC pulls,
// decoupled readings, standing claims and the Entry-number search index.
// Safety rules:
// - `epoch` increases on every dataset or backend switch. Every async result compares its
//   captured epoch before it writes state, so a stale Practice answer never overwrites Final.
// - Unit counts and standing claims come from server payloads only. Nothing is incremented or
//   invented on the device.
// - One metered pull runs at a time. A pull with an unknown outcome always leaves a notice,
//   even when the operator moved to another scheme or dataset in the meantime.

import Foundation
import Observation

/// Result banner of the most recent PBC pull or replay.
struct PullNotice: Equatable, Sendable {
    let tone: Tone
    let entryNumber: String
    let title: String
    let detail: String
    let unavailable: [PbcUnavailable]
    /// True when the operator must refresh `/overview` to reconcile the Cortea meter.
    let needsReconcile: Bool
}

/// A short local notice (draft added, draft updated).
struct LocalNotice: Equatable, Sendable {
    let title: String
    let detail: String
}

/// UI state of the reading request for the selected scheme.
enum ReadingUI: Equatable, Sendable {
    case idle
    case loading
    /// Gemini answered 503 or the request did not complete. Held documents stay readable.
    case unavailable(String)
    case failed(String)
}

/// Latest standing claims, from `/overview` or `/accusations`, whichever is newer.
struct ClaimsSnapshot: Equatable, Sendable {
    enum Status: Equatable, Sendable { case idle, loading, ready, failed(String) }
    var status: Status = .idle
    var claims: [Claim]?
    var fetchedAt: String?
}

/// Entry numbers per scheme, filled from every lead detail the client has seen.
struct EntryIndexState: Equatable, Sendable {
    var byLead: [String: [String]] = [:]
    var building = false
    var done = 0
    var total = 0
}

/// Owns all server-backed workbench state and exposes the operator actions.
@MainActor
@Observable
final class WorkbenchStore {
    private(set) var backendURL: String
    private(set) var client: APIClient
    private(set) var dataset: DatasetKey = Config.defaultDataset
    private(set) var health: Loadable<HealthResponse> = .loading(previous: nil)
    private(set) var overview: Loadable<OverviewResponse> = .loading(previous: nil)
    private(set) var leads: Loadable<LeadsResponse> = .loading(previous: nil)
    private(set) var selectedLeadID: String?
    private(set) var detail: Loadable<LeadDetail> = .idle
    private struct PullScope: Hashable {
        let origin: String
        let dataset: DatasetKey
    }
    private var activePullScope: PullScope { PullScope(origin: backendURL, dataset: dataset) }
    private var pullNotices: [PullScope: PullNotice] = [:]
    private var inFlightPulls: [PullScope: String] = [:]
    var pendingPull: String? { inFlightPulls[activePullScope] }
    var pullNotice: PullNotice? { pullNotices[activePullScope] }
    private(set) var localNotice: LocalNotice?
    private(set) var readingUI: ReadingUI = .idle
    private(set) var claims = ClaimsSnapshot()
    private(set) var entryIndex = EntryIndexState()
    private(set) var leadClaims: [String: [Claim]] = [:]
    private(set) var leadReadings: [String: Reading] = [:]

    /// Cache of safe document views keyed by `dataset:document_id`.
    var documentCache: [String: DocViewResponse] = [:]
    /// Cache of ClickHouse entry lookups keyed by `dataset:entry_number`.
    var entryCache: [String: EntryLookupResponse] = [:]

    @ObservationIgnored private var sessionEnded = false
    @ObservationIgnored private var epoch = 0
    @ObservationIgnored private var indexEpoch = -1
    @ObservationIgnored private var healthTask: Task<Void, Never>?
    @ObservationIgnored private var noticeTask: Task<Void, Never>?
    @ObservationIgnored private let defaults: UserDefaults

    /// Creates the store with the persisted backend URL (or the default).
    init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
        let stored = defaults.string(forKey: Config.backendURLDefaultsKey)
        let url = (stored?.isEmpty == false ? stored : nil) ?? Config.defaultBackendURL
        backendURL = url
        client = APIClient(baseURL: url)
    }

    #if DEBUG
    /// SwiftUI previews only: fills the store from decoded contract payloads without a network
    /// call. Debug builds only; the running app never calls it.
    func loadForPreview(health: HealthResponse?, overview: OverviewResponse?, leads: LeadsResponse?,
                        lead: LeadDetail?, dataset: DatasetKey = .practice) {
        self.dataset = dataset
        self.health = health.map { .loaded($0) } ?? .offline(message: "Backend unreachable (preview)", previous: nil)
        self.overview = overview.map { .loaded($0) } ?? .offline(message: "Backend unreachable (preview)", previous: nil)
        self.leads = leads.map { .loaded($0) } ?? .offline(message: "Backend unreachable (preview)", previous: nil)
        if let lead {
            selectedLeadID = lead.leadId
            detail = .loaded(lead)
            ingest(lead)
        }
    }
    #endif

    // MARK: Derived state

    /// The selected scheme's bundle, only when it matches the selection.
    var lead: LeadDetail? {
        guard let value = detail.value, value.leadId == selectedLeadID else { return nil }
        return value
    }

    /// Health from the last successful answer, or nil when the last call failed.
    var liveHealth: HealthResponse? {
        health.isError ? nil : health.value
    }

    /// Datasets offered by `/api/health`, or the built-in list before it answers.
    var availableDatasets: [DatasetKey] {
        let known = liveHealth?.knownDatasets ?? []
        return known.isEmpty ? Config.datasets : known
    }

    /// The mobile Final case is read-only, including while health is stale.
    var pbcLocked: Bool { dataset == .final }

    /// Drafts and submissions are always locked for the Final case on mobile.
    var accuseLocked: Bool { dataset == .final }

    /// Boot calls with their paths, for the offline panel.
    var bootCalls: [(path: String, failed: Bool, loading: Bool, settled: Bool, error: String?, hasValue: Bool)] {
        [
            ("/api/health", health.isError, health.isLoading, health.isSettled, health.errorMessage, health.value != nil),
            ("/api/datasets/\(dataset.rawValue)/overview", overview.isError, overview.isLoading, overview.isSettled,
             overview.errorMessage, overview.value != nil),
            ("/api/datasets/\(dataset.rawValue)/leads", leads.isError, leads.isLoading, leads.isSettled,
             leads.errorMessage, leads.value != nil),
        ]
    }

    /// True when a boot call failed and nothing was ever loaded for it.
    var hardFailure: Bool { bootCalls.contains { $0.failed && !$0.hasValue } }

    // MARK: Lifecycle

    /// Loads health and the default dataset, then polls health every 60 s.
    func start() {
        guard !sessionEnded, healthTask == nil else { return }
        reloadEverything()
        healthTask = Task { [weak self] in
            while !Task.isCancelled {
                try? await Task.sleep(for: .seconds(Config.healthPollSeconds))
                guard !Task.isCancelled else { return }
                await self?.loadHealth()
            }
        }
    }

    /// Stops the health poll after sign-out. `start()` resumes it after the next sign-in.
    func stop() {
        healthTask?.cancel()
        healthTask = nil
    }

    /// Invalidates queued and in-flight work when the Google account leaves this workbench.
    /// An already-dispatched metered request runs to its answer without scheduling more reads.
    func endSession() {
        stop()
        sessionEnded = true
        epoch += 1
        noticeTask?.cancel()
        selectedLeadID = nil
        detail = .idle
        overview = .idle
        leads = .idle
        health = .idle
        pullNotices = [:]
        inFlightPulls = [:]
        resetDatasetState()
    }

    /// Changes the backend origin, persists it, and reloads everything from the new server.
    func updateBackendURL(_ url: String) {
        let trimmed = url.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !sessionEnded, !trimmed.isEmpty else { return }
        defaults.set(trimmed, forKey: Config.backendURLDefaultsKey)
        backendURL = trimmed
        client = APIClient(baseURL: trimmed)
        epoch += 1
        selectedLeadID = nil
        detail = .idle
        health = .loading(previous: nil)
        overview = .loading(previous: nil)
        leads = .loading(previous: nil)
        resetDatasetState()
        reloadEverything()
    }

    /// Starts health and dataset reads for the current backend.
    private func reloadEverything() {
        let currentEpoch = epoch
        let ds = dataset
        Task { await loadHealth() }
        Task { await loadDataset(ds, epoch: currentEpoch) }
    }

    /// Clears readings, claims and search caches when their dataset context changes.
    private func resetDatasetState() {
        readingUI = .idle
        localNotice = nil
        claims = ClaimsSnapshot()
        entryIndex = EntryIndexState()
        leadClaims = [:]
        leadReadings = [:]
        documentCache = [:]
        entryCache = [:]
        indexEpoch = -1
    }

    // MARK: Loading

    /// Updates the entry index, reading, claims and matching queue row from a scheme detail response.
    private func ingest(_ lead: LeadDetail) {
        entryIndex.byLead[lead.leadId] = lead.entries.map(\.entryNumber)
        leadClaims[lead.leadId] = lead.claims
        leadReadings[lead.leadId] = lead.reading
        if var list = leads.value {
            let summary = lead.summary
            list.leads = list.leads.map { $0.leadId == summary.leadId ? summary : $0 }
            list.lookalikes = list.lookalikes.map { $0.leadId == summary.leadId ? summary : $0 }
            switch leads {
            case .loaded: leads = .loaded(list)
            case .empty: leads = .empty(list)
            case .loading: leads = .loading(previous: list)
            case .offline(let message, _): leads = .offline(message: message, previous: list)
            case .failed(let message, _): leads = .failed(message: message, previous: list)
            case .idle: break
            }
        }
    }

    /// Refreshes `/api/health`, keeping the last value visible.
    func loadHealth() async {
        guard !sessionEnded else { return }
        let origin = backendURL
        health = health.reloading()
        do {
            let response = try await client.health()
            guard !sessionEnded, backendURL == origin else { return }
            health = .loaded(response)
        } catch {
            guard !sessionEnded, backendURL == origin else { return }
            health = .failure(error, previous: health.value)
        }
    }

    /// Indexes a returned scheme and updates the detail pane if that scheme is still selected.
    private func loadLead(_ ds: DatasetKey, leadId: String, epoch captured: Int, quiet: Bool) async {
        guard !sessionEnded, epoch == captured else { return }
        func isActive() -> Bool { epoch == captured && selectedLeadID == leadId }
        if isActive() { detail = .loading(previous: quiet ? detail.value : nil) }
        do {
            let lead = try await client.leadDetail(ds, leadId: leadId)
            guard epoch == captured else { return }
            ingest(lead)
            if isActive() { detail = .loaded(lead) }
        } catch {
            if isActive() { detail = .failure(error, previous: quiet ? detail.value : nil) }
        }
    }

    /// Loads usage and the scheme queue together, then prefetches held schemes for lane classification.
    private func loadDataset(_ ds: DatasetKey, epoch captured: Int) async {
        guard !sessionEnded, epoch == captured else { return }
        overview = overview.reloading()
        leads = leads.reloading()
        let api = client
        async let overviewResult = Self.capture { () async throws(APIError) -> OverviewResponse in try await api.overview(ds) }
        async let leadsResult = Self.capture { () async throws(APIError) -> LeadsResponse in try await api.leads(ds) }
        let (overviewAnswer, leadsAnswer) = await (overviewResult, leadsResult)
        guard epoch == captured else { return }

        switch overviewAnswer {
        case .success(let payload):
            overview = .loaded(payload)
            if let serverClaims = payload.claims, isNewer(payload.claimsFetchedAt, than: claims.fetchedAt) {
                claims = ClaimsSnapshot(status: .ready, claims: serverClaims, fetchedAt: payload.claimsFetchedAt)
            }
        case .failure(let error):
            overview = .failure(error, previous: overview.value)
        }

        switch leadsAnswer {
        case .success(let payload):
            leads = .result(payload, isEmpty: payload.leads.isEmpty && payload.lookalikes.isEmpty)
            indexEpoch = -1
            if selectedLeadID == nil, let first = payload.leads.first ?? payload.lookalikes.first {
                selectLead(first.leadId)
            }
            let held = payload.leads
                .filter { $0.heldEntryCount > 0 && $0.leadId != selectedLeadID }
                .prefix(Config.prefetchHeldLimit)
                .map(\.leadId)
            await prefetch(Array(held), ds: ds, epoch: captured)
        case .failure(let error):
            leads = .failure(error, previous: leads.value)
        }
    }

    /// Loads read-only details for held schemes so queue lanes classify correctly (0 PBC units).
    private func prefetch(_ ids: [String], ds: DatasetKey, epoch captured: Int) async {
        guard !sessionEnded, epoch == captured, !ids.isEmpty else { return }
        let api = client
        await withTaskGroup(of: LeadDetail?.self) { group in
            var cursor = 0
            func addNext() {
                guard cursor < ids.count else { return }
                let id = ids[cursor]
                cursor += 1
                group.addTask { try? await api.leadDetail(ds, leadId: id) }
            }
            for _ in 0..<min(Config.detailConcurrency, ids.count) { addNext() }
            for await fetched in group {
                guard epoch == captured else { group.cancelAll(); return }
                if let fetched { ingest(fetched) }
                addNext()
            }
        }
    }

    /// Runs one request and returns its outcome as a `Result`, so two requests can run in parallel.
    private nonisolated static func capture<T: Sendable>(
        _ operation: @Sendable () async throws(APIError) -> T
    ) async -> Result<T, APIError> {
        do { return .success(try await operation()) } catch { return .failure(error) }
    }

    /// Compares claim snapshot times when both can be parsed and otherwise accepts the incoming snapshot.
    private func isNewer(_ candidate: String?, than current: String?) -> Bool {
        guard let candidate, let current,
              let a = Format.parseISO(candidate), let b = Format.parseISO(current) else { return true }
        return a >= b
    }

    // MARK: Operator actions

    /// Selects a scheme and loads its investigation bundle.
    func selectLead(_ leadId: String) {
        guard !sessionEnded else { return }
        selectedLeadID = leadId
        readingUI = .idle
        // A plain result notice belongs to its scheme. A reconcile notice stays until dismissed.
        if pullNotice?.needsReconcile != true { pullNotices[activePullScope] = nil }
        let captured = epoch
        let ds = dataset
        Task { await loadLead(ds, leadId: leadId, epoch: captured, quiet: false) }
    }

    /// Switches dataset. Bumps the epoch first so in-flight answers for the old dataset drop.
    func switchDataset(_ next: DatasetKey) {
        guard !sessionEnded, next != dataset else { return }
        epoch += 1
        dataset = next
        selectedLeadID = nil
        detail = .idle
        overview = .loading(previous: nil)
        leads = .loading(previous: nil)
        resetDatasetState()
        let captured = epoch
        Task { await loadDataset(next, epoch: captured) }
    }

    /// Reloads health, overview, the queue and the selected scheme. Visible data stays.
    func refreshAll() {
        let captured = epoch
        let ds = dataset
        Task { await loadHealth() }
        Task { await loadDataset(ds, epoch: captured) }
        if let id = selectedLeadID {
            Task { await loadLead(ds, leadId: id, epoch: captured, quiet: true) }
        }
    }

    /// Re-reads `/overview` and the queue. Used to reconcile the meter after an unknown delivery.
    func refreshOverview() {
        let captured = epoch
        let ds = dataset
        let scope = activePullScope
        let notice = pullNotice
        Task {
            await loadDataset(ds, epoch: captured)
            if epoch == captured, !overview.isError, overview.value?.usage?.meteredUnits != nil,
               notice?.needsReconcile == true, pullNotices[scope] == notice {
                pullNotices[scope] = nil
            }
        }
    }

    /// Fetches live standing claims from `GET /accusations`.
    func refreshClaims() async {
        guard !sessionEnded else { return }
        let captured = epoch
        let ds = dataset
        claims.status = .loading
        do {
            let payload = try await client.accusations(ds)
            guard epoch == captured else { return }
            claims = ClaimsSnapshot(status: .ready, claims: payload.claims, fetchedAt: payload.fetchedAt)
        } catch {
            guard epoch == captured else { return }
            claims.status = .failed(error.message)
        }
    }

    /// Reads held Practice documents and merges the result while its original dataset is still active.
    private func runReading(_ ds: DatasetKey, leadId: String, epoch captured: Int, force: Bool) async {
        guard epoch == captured, ds == .practice else { return }
        func isActive() -> Bool { epoch == captured && selectedLeadID == leadId }
        if isActive() { readingUI = .loading }
        do {
            let reading = try await client.reading(ds, leadId: leadId, force: force)
            guard epoch == captured else { return }
            let fresh = try? await client.leadDetail(ds, leadId: leadId)
            guard epoch == captured else { return }
            if var merged = fresh {
                merged.reading = reading
                ingest(merged)
                if isActive() { detail = .loaded(merged) }
            } else if isActive(), var current = detail.value {
                current.reading = reading
                ingest(current)
                detail = .loaded(current)
            }
            if isActive() { readingUI = .idle }
        } catch {
            guard isActive() else { return }
            readingUI = (error.status == 503 || error.isTransport) ? .unavailable(error.message) : .failed(error.message)
        }
    }

    /// Runs or re-runs the Gemini reading for the selected scheme. Costs 0 PBC units.
    func runReading(force: Bool) {
        guard dataset == .practice, let leadId = selectedLeadID else { return }
        let captured = epoch
        let ds = dataset
        Task { await runReading(ds, leadId: leadId, epoch: captured, force: force) }
    }

    /// Pulls or replays PBC documents for exactly one Entry number of the selected scheme,
    /// then starts the reading when new documents arrived or no reading exists.
    func pullEntry(_ entryNumber: String) {
        guard !pbcLocked, pendingPull == nil, let lead,
              lead.entries.contains(where: { $0.entryNumber == entryNumber }) else { return }
        let leadId = lead.leadId
        let captured = epoch
        let ds = dataset
        let scope = activePullScope
        let api = client
        guard pullNotices[scope]?.needsReconcile != true else { return }
        inFlightPulls[scope] = entryNumber
        pullNotices[scope] = nil
        Task {
            defer { inFlightPulls[scope] = nil }
            guard epoch == captured else { return }
            do throws(APIError) {
                let response = try await api.requestPbc(ds, body: PbcRequestBody(leadId: leadId, transactionId: entryNumber))
                guard !sessionEnded else { return }
                pullNotices[scope] = Self.notice(from: response)
                guard epoch == captured else { return }
                if var current = overview.value {
                    current.usage = response.usage
                    current.usageFetchedAt = response.usageFetchedAt
                    overview = .loaded(current)
                }
                ingest(response.lead)
                if selectedLeadID == leadId { detail = .loaded(response.lead) }
                if !response.lead.documents.isEmpty, response.outcome == .fetched || response.lead.reading == nil {
                    await runReading(ds, leadId: leadId, epoch: captured, force: false)
                }
            } catch {
                guard !sessionEnded else { return }
                pullNotices[scope] = Self.notice(from: error, entryNumber: entryNumber)
            }
        }
    }

    /// Dismisses the pull notice, or the local notice when no pull notice is shown.
    func dismissNotice() {
        if let pullNotice {
            if pullNotice.needsReconcile { refreshOverview() } else { pullNotices[activePullScope] = nil }
        } else { localNotice = nil }
    }

    /// Shows a short local notice that hides itself after a few seconds.
    func showLocalNotice(_ notice: LocalNotice) {
        localNotice = notice
        noticeTask?.cancel()
        noticeTask = Task { [weak self] in
            try? await Task.sleep(for: .seconds(Config.toastSeconds))
            guard !Task.isCancelled else { return }
            self?.localNotice = nil
        }
    }

    /// Loads the Entry numbers of every scheme not yet indexed so the queue can search by Entry.
    func ensureEntryIndex() {
        guard let list = leads.value, indexEpoch != epoch else { return }
        indexEpoch = epoch
        let captured = epoch
        let ds = dataset
        let pending = (list.leads + list.lookalikes).map(\.leadId).filter { entryIndex.byLead[$0] == nil }
        guard !pending.isEmpty else { return }
        entryIndex.building = true
        entryIndex.done = 0
        entryIndex.total = pending.count
        let api = client
        Task {
            guard !sessionEnded, epoch == captured else { return }
            await withTaskGroup(of: (String, LeadDetail?).self) { group in
                var cursor = 0
                func addNext() {
                    guard cursor < pending.count else { return }
                    let id = pending[cursor]
                    cursor += 1
                    group.addTask { (id, try? await api.leadDetail(ds, leadId: id)) }
                }
                for _ in 0..<min(Config.detailConcurrency, pending.count) { addNext() }
                for await (id, fetched) in group {
                    guard epoch == captured else { continue }
                    if let fetched {
                        entryIndex.byLead[id] = fetched.entries.map(\.entryNumber)
                        leadClaims[id] = fetched.claims
                    }
                    entryIndex.done += 1
                    addNext()
                }
            }
            if epoch == captured { entryIndex.building = false }
        }
    }

    // MARK: Notices

    private nonisolated static func unitText(_ units: Int) -> String {
        "\(units) new PBC unit\(units == 1 ? "" : "s")"
    }

    /// Notice for a completed pull, worded from the server outcome only.
    nonisolated static func notice(from response: PbcRequestResponse) -> PullNotice {
        let docs = response.documents.count
        let docWord = "document\(docs == 1 ? "" : "s")"
        let (tone, title, detail): (Tone, String, String) = switch response.outcome {
        case .cached:
            (.ok, "Saved Cortea evidence · 0 new PBC units", "\(docs) held \(docWord) served from the local cache.")
        case .fetched:
            (.ok, "Cortea returned \(docs) \(docWord) · \(unitText(response.unitsCharged))",
             "Documents are held in the local cache. The reading starts automatically at 0 units.")
        case .noEvidence:
            (.mute, "Cortea holds no evidence for this Entry · \(unitText(response.unitsCharged))",
             "No document was returned. Pull a different Entry of this scheme.")
        case .unavailable:
            (.warn, "Evidence unavailable · \(unitText(response.unitsCharged))",
             "Cortea listed evidence but did not deliver a usable document.")
        case .unknown:
            (.warn, "Unknown pull outcome · \(unitText(response.unitsCharged))",
             "The server sent an outcome this app does not know. Refresh usage before you pull again.")
        }
        return PullNotice(tone: tone, entryNumber: response.transactionId, title: title, detail: detail,
                          unavailable: response.unavailable, needsReconcile: response.outcome == .unknown)
    }

    /// Notice for a failed pull. Unknown delivery always asks the operator to reconcile.
    nonisolated static func notice(from error: APIError, entryNumber: String) -> PullNotice {
        if case .deliveryUnknown = error {
            return PullNotice(
                tone: .warn, entryNumber: entryNumber, title: "Delivery unknown — the pull got no answer",
                detail: "Cortea may have charged 1 unit. No document is shown because none was confirmed. Refresh usage to read the real meter before you pull again.",
                unavailable: [], needsReconcile: true)
        }
        switch error.status {
        case 403:
            return PullNotice(
                tone: .warn, entryNumber: entryNumber, title: "Final PBC is locked · 0 units charged",
                detail: "The server blocks live Final pulls (ALLOW_MAIN_CASE_PBC is off). Held entries can still be replayed at 0 units.",
                unavailable: [], needsReconcile: false)
        case 422:
            return PullNotice(
                tone: .bad, entryNumber: entryNumber, title: "Pull rejected · 0 units charged",
                detail: "The server refused the Entry for this scheme (\(Self.code(error) ?? "validation error")).",
                unavailable: [], needsReconcile: false)
        case 503:
            return PullNotice(
                tone: .bad, entryNumber: entryNumber, title: "Pull not dispatched · 0 units charged",
                detail: "The request failed before it reached Cortea (\(Self.code(error) ?? "pre_dispatch_error")). You can retry.",
                unavailable: [], needsReconcile: false)
        default:
            return PullNotice(
                tone: .bad, entryNumber: entryNumber, title: "Pull failed",
                detail: "\(error.message). Refresh usage to confirm the meter before you retry.",
                unavailable: [], needsReconcile: true)
        }
    }

    private nonisolated static func code(_ error: APIError) -> String? {
        if case .http(_, let code, _, _) = error { return code }
        return nil
    }
}
