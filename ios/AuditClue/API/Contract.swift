// Contract.swift
// Codable wire models for the frozen FastAPI contract (CONTRACT.md §4), ported one to one from
// `frontend/src/types/contract.ts`, which wins where CONTRACT.md differs.
// Decoding rules:
// - Arrays the UI iterates decode to `[]` when the server omits them (`@EmptyDefault`).
// - String unions decode unknown values to an explicit `.unknown` case, so a new server value
//   renders as "unknown" instead of failing the whole payload.
// - Fields the contract deleted (scores, verdicts, bounding boxes, HTML previews) do not exist.

import Foundation

// MARK: - Decoding helpers

/// A string enum that decodes values it does not know to `fallback` instead of throwing.
protocol ResilientStringEnum: RawRepresentable, Codable, Sendable, Hashable where RawValue == String {
    /// Case used for any raw value this client does not recognise.
    static var fallback: Self { get }
}

extension ResilientStringEnum {
    /// Decodes a raw string and maps unknown values to `fallback`.
    init(from decoder: any Decoder) throws {
        let raw = try decoder.singleValueContainer().decode(String.self)
        self = Self(rawValue: raw) ?? Self.fallback
    }

    /// Encodes the raw string value.
    func encode(to encoder: any Encoder) throws {
        var container = encoder.singleValueContainer()
        try container.encode(rawValue)
    }
}

/// Decodes a missing or `null` array as `[]`, mirroring `asArray()` in `client.ts`.
@propertyWrapper
struct EmptyDefault<Element: Codable & Sendable & Hashable>: Codable, Sendable, Hashable {
    var wrappedValue: [Element]

    init(wrappedValue: [Element]) {
        self.wrappedValue = wrappedValue
    }

    init(from decoder: any Decoder) throws {
        let container = try decoder.singleValueContainer()
        wrappedValue = container.decodeNil() ? [] : try container.decode([Element].self)
    }

    func encode(to encoder: any Encoder) throws {
        var container = encoder.singleValueContainer()
        try container.encode(wrappedValue)
    }
}

extension KeyedDecodingContainer {
    /// Lets synthesized `Codable` treat an absent key as an empty array.
    func decode<T>(_ type: EmptyDefault<T>.Type, forKey key: Key) throws -> EmptyDefault<T> {
        try decodeIfPresent(type, forKey: key) ?? EmptyDefault(wrappedValue: [])
    }
}

/// Any JSON value. Used for ClickHouse rows in `GET /entries/{entry_number}`.
enum JSONValue: Codable, Sendable, Hashable {
    case string(String)
    case number(Double)
    case bool(Bool)
    case array([JSONValue])
    case object([String: JSONValue])
    case null

    init(from decoder: any Decoder) throws {
        let container = try decoder.singleValueContainer()
        if container.decodeNil() {
            self = .null
        } else if let value = try? container.decode(Bool.self) {
            self = .bool(value)
        } else if let value = try? container.decode(Double.self) {
            self = .number(value)
        } else if let value = try? container.decode(String.self) {
            self = .string(value)
        } else if let value = try? container.decode([JSONValue].self) {
            self = .array(value)
        } else {
            self = .object(try container.decode([String: JSONValue].self))
        }
    }

    func encode(to encoder: any Encoder) throws {
        var container = encoder.singleValueContainer()
        switch self {
        case .string(let value): try container.encode(value)
        case .number(let value): try container.encode(value)
        case .bool(let value): try container.encode(value)
        case .array(let value): try container.encode(value)
        case .object(let value): try container.encode(value)
        case .null: try container.encodeNil()
        }
    }

    /// Plain text for one table cell, matching `cellText()` in `utils/format.ts`.
    var displayText: String {
        switch self {
        case .string(let value): return value
        case .number(let value):
            if value.rounded() == value, abs(value) < 1e15 { return String(Int64(value)) }
            return String(value)
        case .bool(let value): return value ? "true" : "false"
        case .null: return ""
        case .array, .object:
            guard let data = try? JSONEncoder().encode(self) else { return "" }
            return String(decoding: data, as: UTF8.self)
        }
    }
}

// MARK: - Shared enums

/// Dataset key in every `/api/datasets/{ds}` route.
enum DatasetKey: String, Codable, Sendable, Hashable, CaseIterable, Identifiable {
    case practice
    case final

    var id: String { rawValue }
}

// MARK: - 4.1 GET /api/health

enum EngineLocation: String, ResilientStringEnum {
    case local, cloud, unknown
    static let fallback = EngineLocation.unknown
}

/// `GET /api/health`: engine, Gemini, Cortea token and read-only lock status.
struct HealthResponse: Codable, Sendable, Hashable {
    struct Engine: Codable, Sendable, Hashable {
        let name: String
        let location: EngineLocation
        let scanSeconds: Double?

        enum CodingKeys: String, CodingKey {
            case name, location
            case scanSeconds = "scan_seconds"
        }
    }

    struct Gemini: Codable, Sendable, Hashable {
        let model: String
        let reachable: Bool?
    }

    struct Cortea: Codable, Sendable, Hashable {
        let tokenExpiresAt: String?

        enum CodingKeys: String, CodingKey {
            case tokenExpiresAt = "token_expires_at"
        }
    }

    /// `true` means the Final write path is locked (env-driven, read-only).
    struct Locks: Codable, Sendable, Hashable {
        let finalPbc: Bool
        let finalAccuse: Bool

        enum CodingKeys: String, CodingKey {
            case finalPbc = "final_pbc"
            case finalAccuse = "final_accuse"
        }
    }

    let engine: Engine
    let gemini: Gemini
    let cortea: Cortea
    let locks: Locks
    @EmptyDefault var datasets: [String]

    /// Datasets this client can label, in server order.
    var knownDatasets: [DatasetKey] {
        datasets.compactMap(DatasetKey.init(rawValue:))
    }
}

// MARK: - 4.2 GET /api/datasets/{ds}/overview

/// Cortea meter. Only `metered_units` is read; other keys are ignored.
struct Usage: Codable, Sendable, Hashable {
    let meteredUnits: Int?

    enum CodingKeys: String, CodingKey {
        case meteredUnits = "metered_units"
    }
}

/// `GET /overview`: authoritative Cortea meter and standing claims (`null` when unreachable).
struct OverviewResponse: Codable, Sendable, Hashable {
    let dataset: String
    let ledgerRows: Int
    let uniqueEntries: Int
    var usage: Usage?
    var usageFetchedAt: String?
    let claims: [Claim]?
    let claimsFetchedAt: String?

    enum CodingKeys: String, CodingKey {
        case dataset, usage, claims
        case ledgerRows = "ledger_rows"
        case uniqueEntries = "unique_entries"
        case usageFetchedAt = "usage_fetched_at"
        case claimsFetchedAt = "claims_fetched_at"
    }
}

// MARK: - 4.3 GET /api/datasets/{ds}/leads

/// One canonical person row from `company/staff-directory.csv`.
struct Person: Codable, Sendable, Hashable {
    let personId: String?
    let employeeId: String
    let name: String
    let title: String?
    let department: String?

    enum CodingKeys: String, CodingKey {
        case name, title, department
        case personId = "person_id"
        case employeeId = "employee_id"
    }
}

enum LedgerRole: String, ResilientStringEnum {
    case preparer, approver, unknown
    static let fallback = LedgerRole.unknown
}

/// Ledger `Preparer` / `Approver` metadata. Never a finding on its own.
struct LedgerActor: Codable, Sendable, Hashable {
    let personId: String?
    let employeeId: String
    let name: String
    let title: String?
    let department: String?
    let ledgerRole: LedgerRole

    enum CodingKeys: String, CodingKey {
        case name, title, department
        case personId = "person_id"
        case employeeId = "employee_id"
        case ledgerRole = "ledger_role"
    }
}

enum EntityKind: String, ResilientStringEnum {
    case supplier, customer, employee, none, unknown
    static let fallback = EntityKind.unknown
}

enum LeadState: String, ResilientStringEnum {
    case noDocs = "no_docs"
    case docsHeld = "docs_held"
    case actorNamed = "actor_named"
    case accused
    case lookalike
    case unknown
    static let fallback = LeadState.unknown
}

/// Counterparty of a scheme.
struct LeadEntity: Codable, Sendable, Hashable {
    let id: String?
    let name: String?
    let kind: EntityKind
}

/// One scheme in the queue. A lead is a scheme, never a pre-judged person.
struct LeadSummary: Codable, Sendable, Hashable, Identifiable {
    let leadId: String
    let title: String
    @EmptyDefault var typologies: [String]
    let entity: LeadEntity
    @EmptyDefault var ledgerActors: [LedgerActor]
    let entryCount: Int
    let exposureAmount: Double
    let heldEntryCount: Int
    let state: LeadState
    let namedActor: Person?
    let clearedReason: String?

    var id: String { leadId }

    enum CodingKeys: String, CodingKey {
        case title, typologies, entity, state
        case leadId = "lead_id"
        case ledgerActors = "ledger_actors"
        case entryCount = "entry_count"
        case exposureAmount = "exposure_amount"
        case heldEntryCount = "held_entry_count"
        case namedActor = "named_actor"
        case clearedReason = "cleared_reason"
    }
}

/// `GET /leads`: server-ordered schemes plus cleared look-alikes. Order is preserved.
struct LeadsResponse: Codable, Sendable, Hashable {
    @EmptyDefault var leads: [LeadSummary]
    @EmptyDefault var lookalikes: [LeadSummary]
}

// MARK: - 4.4 GET /api/datasets/{ds}/leads/{lead_id}

/// One detector signal with its `records/` paths.
struct LeadSignal: Codable, Sendable, Hashable {
    let code: String
    let summary: String
    @EmptyDefault var recordPaths: [String]

    enum CodingKeys: String, CodingKey {
        case code, summary
        case recordPaths = "record_paths"
    }
}

enum PullState: String, ResilientStringEnum {
    case notPulled = "not_pulled"
    case held
    case noEvidence = "no_evidence"
    case unavailable
    case unknown
    static let fallback = PullState.unknown
}

/// One Entry number of a scheme with its PBC pull state.
struct LeadEntry: Codable, Sendable, Hashable, Identifiable {
    let entryNumber: String
    let postingDate: String
    let source: String
    let documentNumber: String
    let memo: String
    let amount: Double
    let preparer: String
    let approver: String
    let diagnostic: Bool
    let pull: PullState
    @EmptyDefault var documentIds: [String]

    var id: String { entryNumber }

    enum CodingKeys: String, CodingKey {
        case source, memo, amount, preparer, approver, diagnostic, pull
        case entryNumber = "entry_number"
        case postingDate = "posting_date"
        case documentNumber = "document_number"
        case documentIds = "document_ids"
    }
}

/// Metadata of one held PBC document.
struct DocMeta: Codable, Sendable, Hashable, Identifiable {
    let documentId: String
    let entryNumber: String
    let filename: String
    let contentType: String
    let sha256: String

    var id: String { documentId }

    enum CodingKeys: String, CodingKey {
        case filename, sha256
        case documentId = "document_id"
        case entryNumber = "entry_number"
        case contentType = "content_type"
    }
}

/// `GET /leads/{lead_id}`: full investigation bundle for one scheme (`LeadSummary` plus detail).
struct LeadDetail: Codable, Sendable, Hashable, Identifiable {
    let leadId: String
    let title: String
    @EmptyDefault var typologies: [String]
    let entity: LeadEntity
    @EmptyDefault var ledgerActors: [LedgerActor]
    let entryCount: Int
    let exposureAmount: Double
    let heldEntryCount: Int
    let state: LeadState
    let namedActor: Person?
    let clearedReason: String?
    @EmptyDefault var signals: [LeadSignal]
    @EmptyDefault var entries: [LeadEntry]
    @EmptyDefault var documents: [DocMeta]
    var reading: Reading?
    @EmptyDefault var claims: [Claim]

    var id: String { leadId }

    enum CodingKeys: String, CodingKey {
        case title, typologies, entity, state, signals, entries, documents, reading, claims
        case leadId = "lead_id"
        case ledgerActors = "ledger_actors"
        case entryCount = "entry_count"
        case exposureAmount = "exposure_amount"
        case heldEntryCount = "held_entry_count"
        case namedActor = "named_actor"
        case clearedReason = "cleared_reason"
    }

    /// The queue-card projection of this bundle.
    var summary: LeadSummary {
        LeadSummary(
            leadId: leadId, title: title, typologies: typologies, entity: entity,
            ledgerActors: ledgerActors, entryCount: entryCount, exposureAmount: exposureAmount,
            heldEntryCount: heldEntryCount, state: state, namedActor: namedActor,
            clearedReason: clearedReason
        )
    }
}

// MARK: - 4.5 GET /api/datasets/{ds}/entries/{entry_number}

/// All journal lines of one Entry number from ClickHouse.
struct EntryLookupResponse: Codable, Sendable, Hashable {
    let entryNumber: String
    @EmptyDefault var columns: [String]
    @EmptyDefault var rows: [[String: JSONValue]]

    enum CodingKeys: String, CodingKey {
        case columns, rows
        case entryNumber = "entry_number"
    }
}

// MARK: - 4.6 POST /api/datasets/{ds}/pbc/request

/// Body of `POST /pbc/request`: exactly one Entry number.
struct PbcRequestBody: Codable, Sendable, Hashable {
    let leadId: String
    let transactionId: String

    enum CodingKeys: String, CodingKey {
        case leadId = "lead_id"
        case transactionId = "transaction_id"
    }
}

enum PbcOutcome: String, ResilientStringEnum {
    case fetched, cached
    case noEvidence = "no_evidence"
    case unavailable
    case unknown
    static let fallback = PbcOutcome.unknown
}

/// A reference Cortea listed but did not deliver as a usable document.
struct PbcUnavailable: Codable, Sendable, Hashable {
    let reference: String
    let status: String
    let reason: String
}

/// Result of one PBC pull or replay.
struct PbcRequestResponse: Codable, Sendable, Hashable {
    let transactionId: String
    let outcome: PbcOutcome
    let unitsCharged: Int
    @EmptyDefault var documents: [DocMeta]
    @EmptyDefault var unavailable: [PbcUnavailable]
    let usage: Usage?
    let usageFetchedAt: String?
    let lead: LeadDetail

    enum CodingKeys: String, CodingKey {
        case outcome, documents, unavailable, usage, lead
        case transactionId = "transaction_id"
        case unitsCharged = "units_charged"
        case usageFetchedAt = "usage_fetched_at"
    }
}

// MARK: - 4.7 GET /api/datasets/{ds}/pbc/documents/{doc_id}

/// One block of server-extracted text: a paragraph or a row of cells.
enum TextBlock: Codable, Sendable, Hashable {
    case paragraph(String)
    case row([String])

    private enum CodingKeys: String, CodingKey { case type, text, cells }

    init(from decoder: any Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        let type = try container.decodeIfPresent(String.self, forKey: .type) ?? "p"
        if type == "row" {
            self = .row(try container.decodeIfPresent([String].self, forKey: .cells) ?? [])
        } else {
            self = .paragraph(try container.decodeIfPresent(String.self, forKey: .text) ?? "")
        }
    }

    func encode(to encoder: any Encoder) throws {
        var container = encoder.container(keyedBy: CodingKeys.self)
        switch self {
        case .paragraph(let text):
            try container.encode("p", forKey: .type)
            try container.encode(text, forKey: .text)
        case .row(let cells):
            try container.encode("row", forKey: .type)
            try container.encode(cells, forKey: .cells)
        }
    }
}

/// CSV view: preamble key-value rows, header, and up to 500 rows.
struct TableView: Sendable, Hashable {
    let meta: [(key: String, value: String)]
    let columns: [String]
    let rows: [[String]]
    let truncated: Bool

    static func == (lhs: TableView, rhs: TableView) -> Bool {
        lhs.columns == rhs.columns && lhs.rows == rhs.rows && lhs.truncated == rhs.truncated
            && lhs.meta.map(\.key) == rhs.meta.map(\.key) && lhs.meta.map(\.value) == rhs.meta.map(\.value)
    }

    func hash(into hasher: inout Hasher) {
        hasher.combine(columns)
        hasher.combine(rows)
        hasher.combine(truncated)
    }
}

/// Raster view: server page paths (`/api/.../image/{page}`) and optional extracted text.
struct ImageView: Sendable, Hashable {
    let pages: [String]
    let text: String?
}

/// Safe document view returned by the server. Never raw HTML.
enum DocView: Codable, Sendable, Hashable {
    case table(TableView)
    case text([TextBlock])
    case image(ImageView)
    case unsupported(String)

    private enum CodingKeys: String, CodingKey { case kind, meta, columns, rows, truncated, blocks, pages, text }

    init(from decoder: any Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        let kind = try container.decode(String.self, forKey: .kind)
        switch kind {
        case "table":
            let meta = try container.decodeIfPresent([[String]].self, forKey: .meta) ?? []
            self = .table(TableView(
                meta: meta.map { (key: $0.first ?? "", value: $0.count > 1 ? $0[1] : "") },
                columns: try container.decodeIfPresent([String].self, forKey: .columns) ?? [],
                rows: try container.decodeIfPresent([[String]].self, forKey: .rows) ?? [],
                truncated: try container.decodeIfPresent(Bool.self, forKey: .truncated) ?? false
            ))
        case "text":
            self = .text(try container.decodeIfPresent([TextBlock].self, forKey: .blocks) ?? [])
        case "image":
            self = .image(ImageView(
                pages: try container.decodeIfPresent([String].self, forKey: .pages) ?? [],
                text: try container.decodeIfPresent(String.self, forKey: .text)
            ))
        default:
            self = .unsupported(kind)
        }
    }

    func encode(to encoder: any Encoder) throws {
        var container = encoder.container(keyedBy: CodingKeys.self)
        switch self {
        case .table(let view):
            try container.encode("table", forKey: .kind)
            try container.encode(view.meta.map { [$0.key, $0.value] }, forKey: .meta)
            try container.encode(view.columns, forKey: .columns)
            try container.encode(view.rows, forKey: .rows)
            try container.encode(view.truncated, forKey: .truncated)
        case .text(let blocks):
            try container.encode("text", forKey: .kind)
            try container.encode(blocks, forKey: .blocks)
        case .image(let view):
            try container.encode("image", forKey: .kind)
            try container.encode(view.pages, forKey: .pages)
            try container.encode(view.text, forKey: .text)
        case .unsupported(let kind):
            try container.encode(kind, forKey: .kind)
        }
    }
}

/// `GET /pbc/documents/{doc_id}`: document metadata plus its safe view.
struct DocViewResponse: Codable, Sendable, Hashable {
    let documentId: String
    let entryNumber: String
    let filename: String
    let contentType: String
    let sha256: String
    let view: DocView

    enum CodingKeys: String, CodingKey {
        case filename, sha256, view
        case documentId = "document_id"
        case entryNumber = "entry_number"
        case contentType = "content_type"
    }
}

// MARK: - 4.8 POST /api/datasets/{ds}/leads/{lead_id}/reading

enum QuoteSupports: String, ResilientStringEnum {
    case actor, scheme, innocent, unknown
    static let fallback = QuoteSupports.unknown
}

enum QuoteVerified: String, ResilientStringEnum {
    case textMatch = "text_match"
    case modelReadImage = "model_read_image"
    case notFound = "not_found"
    case unknown
    static let fallback = QuoteVerified.unknown
}

/// One quote the reading cites, with the server's verification result.
struct ReadingQuote: Codable, Sendable, Hashable {
    let documentId: String
    let text: String
    let supports: QuoteSupports
    let verified: QuoteVerified

    enum CodingKeys: String, CodingKey {
        case text, supports, verified
        case documentId = "document_id"
    }
}

enum CheckStatus: String, ResilientStringEnum, CaseIterable {
    case pass, fail, warn, unknown
    static let fallback = CheckStatus.unknown
}

/// One deterministic server check. `code` stays a string so a new code still renders.
struct ReadingCheck: Codable, Sendable, Hashable {
    let code: String
    let status: CheckStatus
    let detail: String
    let source: String?
}

/// Gemini reading plus the nine deterministic checks.
struct Reading: Codable, Sendable, Hashable {
    let model: String
    let promptVersion: String
    let readAt: String
    let cached: Bool
    let namedActor: Person?
    @EmptyDefault var quotes: [ReadingQuote]
    @EmptyDefault var checks: [ReadingCheck]
    let draftReasoning: String

    enum CodingKeys: String, CodingKey {
        case model, cached, quotes, checks
        case promptVersion = "prompt_version"
        case readAt = "read_at"
        case namedActor = "named_actor"
        case draftReasoning = "draft_reasoning"
    }

    init(from decoder: any Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        model = try container.decodeIfPresent(String.self, forKey: .model) ?? "unknown model"
        promptVersion = try container.decodeIfPresent(String.self, forKey: .promptVersion) ?? "unknown"
        readAt = try container.decodeIfPresent(String.self, forKey: .readAt) ?? ""
        cached = try container.decodeIfPresent(Bool.self, forKey: .cached) ?? false
        namedActor = try container.decodeIfPresent(Person.self, forKey: .namedActor)
        _quotes = try container.decode(EmptyDefault<ReadingQuote>.self, forKey: .quotes)
        _checks = try container.decode(EmptyDefault<ReadingCheck>.self, forKey: .checks)
        draftReasoning = try container.decodeIfPresent(String.self, forKey: .draftReasoning) ?? ""
    }
}

/// Body of `POST /reading`.
struct ReadingRequestBody: Codable, Sendable, Hashable {
    let force: Bool?
}

// MARK: - 4.9 accuse/start-2fa, accuse/confirm, accusations

/// One accusation draft as sent to `start-2fa`.
struct AccusationDraft: Codable, Sendable, Hashable {
    let name: String
    let employeeId: String
    let transactionIds: [String]
    let documentIds: [String]
    let reasoning: String

    enum CodingKeys: String, CodingKey {
        case name, reasoning
        case employeeId = "employee_id"
        case transactionIds = "transaction_ids"
        case documentIds = "document_ids"
    }
}

enum ClaimStatus: String, ResilientStringEnum {
    case correct, wrong, recorded, withdrawn, unknown
    static let fallback = ClaimStatus.unknown
}

/// One standing claim from Cortea.
struct Claim: Codable, Sendable, Hashable, Identifiable {
    let accusationId: String
    let name: String
    let employeeId: String
    @EmptyDefault var transactionIds: [String]
    @EmptyDefault var documentIds: [String]
    let status: ClaimStatus
    let submittedAt: String?
    let entriesMatched: Int?
    let entriesCited: Int?

    var id: String { accusationId }

    enum CodingKeys: String, CodingKey {
        case name, status
        case accusationId = "accusation_id"
        case employeeId = "employee_id"
        case transactionIds = "transaction_ids"
        case documentIds = "document_ids"
        case submittedAt = "submitted_at"
        case entriesMatched = "entries_matched"
        case entriesCited = "entries_cited"
    }
}

/// Body of `POST /accuse/start-2fa`.
struct Start2faRequest: Codable, Sendable, Hashable {
    let operatorPassphrase: String
    let drafts: [AccusationDraft]

    enum CodingKeys: String, CodingKey {
        case drafts
        case operatorPassphrase = "operator_passphrase"
    }
}

enum TwoFactorChannel: String, ResilientStringEnum {
    case sms, sandbox, unknown
    static let fallback = TwoFactorChannel.unknown
}

/// `start-2fa` answer: the frozen drafts and where the one-time code went. Never the code.
struct Start2faResponse: Codable, Sendable, Hashable {
    let requestId: String
    let channel: TwoFactorChannel
    let destinationHint: String
    let expiresAt: String
    @EmptyDefault var drafts: [AccusationDraft]

    enum CodingKeys: String, CodingKey {
        case channel, drafts
        case requestId = "request_id"
        case destinationHint = "destination_hint"
        case expiresAt = "expires_at"
    }
}

/// One per-draft validation error from a 422 answer.
struct DraftFieldError: Codable, Sendable, Hashable {
    let index: Int
    let field: String
    let message: String
}

/// Body of `POST /accuse/confirm`.
struct ConfirmRequest: Codable, Sendable, Hashable {
    let requestId: String
    let code: String

    enum CodingKeys: String, CodingKey {
        case code
        case requestId = "request_id"
    }
}

enum ReceiptOutcome: String, ResilientStringEnum {
    case correct, wrong, recorded, rejected
    case deliveryUnknown = "delivery_unknown"
    case notSent = "not_sent"
    case unknown
    static let fallback = ReceiptOutcome.unknown
}

/// One server receipt per submitted draft.
struct Receipt: Codable, Sendable, Hashable {
    let index: Int
    let name: String
    let employeeId: String
    let outcome: ReceiptOutcome
    let accusationId: String?
    let entriesMatched: Int?
    let entriesCited: Int?
    let message: String

    enum CodingKeys: String, CodingKey {
        case index, name, outcome, message
        case employeeId = "employee_id"
        case accusationId = "accusation_id"
        case entriesMatched = "entries_matched"
        case entriesCited = "entries_cited"
    }
}

/// `confirm` answer.
struct ConfirmResponse: Codable, Sendable, Hashable {
    let verified: Bool
    @EmptyDefault var receipts: [Receipt]
}

/// `GET /accusations`: live standing claims.
struct AccusationsResponse: Codable, Sendable, Hashable {
    @EmptyDefault var claims: [Claim]
    let fetchedAt: String

    enum CodingKeys: String, CodingKey {
        case claims
        case fetchedAt = "fetched_at"
    }
}
