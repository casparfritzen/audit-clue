// EvidenceCatalog.swift
// Read-only catalogs from held scheme documents and the Google-gated Final release gateway.
import Foundation

struct ReleasedEvidenceRecord: Decodable, Identifiable {
    let id, path, title: String
    let bytes: Int
    let sha256, format: String
}
struct EvidenceUse: Identifiable {
    let id: String
    let title: String
}
struct HeldEvidence {
    var meta: DocMeta
    var uses: [EvidenceUse] = []
    var reading: Reading?
    var quotes: [ReadingQuote] = []
    var modelRead: Bool { quotes.contains { $0.verified == .modelReadImage } }
}
enum CatalogFile: Identifiable {
    case local(LocalEvidence), held(HeldEvidence), released(ReleasedEvidenceRecord)
    var id: String {
        switch self {
        case .local(let file): "local:\(file.id)"
        case .held(let file): "held:\(file.meta.documentId)"
        case .released(let file): "released:\(file.id)"
        }
    }
    var filename: String {
        switch self {
        case .local(let file): file.current.filename
        case .held(let file): file.meta.filename
        case .released(let file): (file.path as NSString).lastPathComponent
        }
    }
    var batch: String {
        switch self {
        case .local(let file): file.batch.uuidString
        case .held(let file): "pbc:\(file.meta.entryNumber)"
        case .released: "release"
        }
    }
    var batchName: String {
        switch self {
        case .local(let file): file.batchName + (file.batchName == "Initial bundle" ? "" : " · \(file.date.formatted(date: .abbreviated, time: .shortened))")
        case .held(let file): "PBC · \(file.meta.entryNumber)"
        case .released: "Final release"
        }
    }
    var status: String {
        switch self {
        case .local(let f):
            switch f.read.outcome {
            case .extracted: "Extracted"
            case .empty: "Empty"
            case .failed: "Couldn’t be read"
            case .queued: "Extracting…"
            case .recognized: "Read by OCR"
            case .partial: "Partially read"
            }
        case .held(let f): f.modelRead ? "Read by model" : "Held"
        case .released: "Released"
        }
    }
    var needsLook: Bool {
        switch self { case .local(let f): [.recognized,.partial,.failed,.empty].contains(f.read.outcome); case .held(let f): f.modelRead; case .released: false }
    }
    var summary: String {
        switch self {
        case .local(let f): "\(f.date.formatted(date: .abbreviated, time: .omitted)) · \(f.read.summary)"
        case .held(let f): "\(f.meta.entryNumber) · \(status)"
        case .released(let f): "\(f.format.uppercased()) · \(f.bytes.formatted(.byteCount(style: .file)))"
        }
    }
}

struct EvidenceCatalog {
    var remote: [CatalogFile] = []
    var warning: String?

    /// Resolves cached PBC evidence with GET requests only. A failed source remains visibly incomplete.
    @MainActor static func fetch(store: WorkbenchStore, auth: AuthService) async -> Self {
        let dataset = store.dataset, client = store.client, current = store.lead, queue = store.leads.value
        var errors: [String] = []
        var catalog = Self()
        if dataset == .final && auth.isSignedIn {
            do { catalog.remote += try await ReleaseGateway.files(auth: auth).map { CatalogFile.released($0) } }
            catch { errors.append("Final release unavailable. \(error.localizedDescription)") }
        }
        var details: [LeadDetail] = current.map { [$0] } ?? []
        let leads = (queue?.leads ?? []) + (queue?.lookalikes ?? [])
        var failed = 0
        for lead in leads where lead.heldEntryCount > 0 && lead.leadId != current?.leadId {
            if Task.isCancelled { return .init() }
            do { details.append(try await client.leadDetail(dataset, leadId: lead.leadId)) } catch { failed += 1 }
        }
        catalog.remote += heldFiles(details)
        if failed > 0 { errors.append("Held documents unavailable for \(failed) schemes.") }
        if queue == nil { errors.append("The scheme queue hasn’t supplied its held-file inventory.") }
        catalog.warning = errors.isEmpty ? nil : errors.joined(separator: " ")
        return catalog
    }

    /// Combines cache-only documents by ID and records scheme use only for an actual citation or check.
    static func heldFiles(_ details: [LeadDetail]) -> [CatalogFile] {
        var held: [String:HeldEvidence] = [:]
        for detail in details {
            for doc in detail.documents {
                var file = held[doc.documentId] ?? HeldEvidence(meta: doc)
                let reading = detail.reading
                let quotes = (reading?.quotes ?? []).filter { $0.documentId == doc.documentId }
                let unique = detail.documents.filter { $0.filename == doc.filename }.count == 1
                let checked = unique && (reading?.checks.contains { $0.source == doc.filename } == true)
                let cited = detail.claims.contains { $0.documentIds.contains(doc.documentId) }
                if checked || cited || quotes.contains(where: { $0.verified == .textMatch || $0.verified == .modelReadImage }) {
                    if !file.uses.contains(where: { $0.id == detail.id }) { file.uses.append(.init(id: detail.id, title: detail.title)) }
                }
                if let reading, checked || !quotes.isEmpty, reading.readAt >= (file.reading?.readAt ?? "") {
                    file.reading = reading; file.quotes = quotes
                }
                held[doc.documentId] = file
            }
        }
        return held.values.sorted { $0.meta.filename < $1.meta.filename }.map { .held($0) }
    }
}

@MainActor enum ReleaseGateway {
    private struct Index: Decodable { let files: [ReleasedEvidenceRecord] }
    private static let path = "/workbench/api/datasets/final/released"

    /// Uses only the deployed gateway and a fixed, server-defined 24-hex-character release ID.
    static func url(for id: String? = nil, page: Int? = nil) throws -> URL {
        var route = path
        if let id {
            guard id.utf8.count == 24, id.utf8.allSatisfy({ (48...57).contains($0) || (97...102).contains($0) }) else {
                throw EvidenceFailure("Invalid release record identifier.")
            }
            route += "/\(id)"
        }
        if let page {
            guard id != nil, (0..<100).contains(page) else { throw EvidenceFailure("Invalid release page.") }
            route += "/image/\(page)"
        }
        guard let url = URL(string: Config.Auth.origin + route) else { throw EvidenceFailure("Invalid release URL.") }
        return url
    }

    /// Sends a credential-scoped read through the app’s authenticated session.
    private static func bytes(_ url: URL, auth: AuthService) async throws -> Data {
        let (data, response) = try await auth.send(URLRequest(url: url, timeoutInterval: Config.Timeout.read))
        guard (200..<300).contains(response.statusCode) else { throw EvidenceFailure("The release server returned HTTP \(response.statusCode).") }
        return data
    }
    /// Decodes the published file list for the Final dataset.
    static func files(auth: AuthService) async throws -> [ReleasedEvidenceRecord] {
        try JSONDecoder().decode(Index.self, from: await bytes(url(), auth: auth)).files
    }
    /// Retrieves the published source view and verifies its document identifier.
    static func source(_ id: String, auth: AuthService) async throws -> DocViewResponse {
        let source = try JSONDecoder().decode(DocViewResponse.self, from: await bytes(url(for: id), auth: auth))
        guard source.documentId == id else { throw EvidenceFailure("The release source belongs to a different record.") }
        return source
    }
    /// Validates a release image path against its record and page before loading the bytes.
    static func image(_ id: String, path supplied: String, auth: AuthService) async throws -> Data {
        guard let page = Int((supplied as NSString).lastPathComponent) else { throw EvidenceFailure("Invalid release page.") }
        let safe = try url(for: id, page: page)
        guard safe.path == supplied else { throw EvidenceFailure("Invalid release page path.") }
        return try await bytes(safe, auth: auth)
    }
}
