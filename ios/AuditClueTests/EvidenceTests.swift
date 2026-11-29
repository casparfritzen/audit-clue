// EvidenceTests.swift
// Local source fidelity, resumable case creation and account isolation. All fixtures are synthetic.
import Foundation
import Testing
import PDFKit
import UIKit
@testable import AuditClue

@Suite("Evidence extraction and intake")
struct EvidenceTests {
    /// Bounded CSV preview counts every real row and handles multiline values and escaped quotes.
    @Test func quotedCSV() throws {
        let csv = "\u{FEFF}Doc ref,Posted on,Memo\r\nE1,2025-01-01,\"Line 1\r\n\"\"quoted\"\"\"\r\n" +
            (2...40).map { "E\($0),2025-02-01,Normal" }.joined(separator: "\n")
        let table = try EvidenceTableReader.csv(Data(csv.utf8), parser: "CSV")
        #expect(table.rows == 40)
        #expect(table.preview.count == IntakeBounds.previewRows)
        #expect(table.preview.first?.last == "Line 1\r\n\"quoted\"")
        #expect(table.columns.first == "Doc ref")
        #expect(throws: EvidenceFailure.self) {
            try EvidenceTableReader.csv(Data("A,B\n1,\"unclosed".utf8), parser: "CSV")
        }
        #expect(throws: EvidenceFailure.self) {
            try EvidenceTableReader.csv(Data("A,B\n1".utf8), parser: "CSV")
        }
        let empty = try EvidenceTableReader.csv(Data("A,B\n".utf8), parser: "CSV")
        #expect(empty.outcome == .empty)
    }

    /// A gzip-compressed ledger and a workbook with sparse cells/shared strings use actual source counts.
    @Test func compressedTables() throws {
        let gzip = try #require(Data(base64Encoded: "H4sIAAAAAAAC/3PJT1YoSk3TCcgvLklNUcjP43I1MNQxMjAy1TUw1DWw5AIAb1Hs/yEAAAA="))
        let expanded = try EvidenceTableReader.inflateBytes(gzip, gzip: true, limit: 512)
        #expect(try EvidenceTableReader.csv(expanded, parser: "gzip").preview == [["E01", "2025-01-09"]])
        #expect(throws: EvidenceFailure.self) { try EvidenceTableReader.inflateBytes(gzip, gzip: true, limit: 8) }
        let workbook = try #require(Data(base64Encoded: "UEsDBBQAAAAIAOtmfV13dvYYSQAAAFoAAAAPAAAAeGwvd29ya2Jvb2sueG1ssynPL8pOys/PVqjIzckrtiqyVSotyrMqSS0uUbKzKc5ITS0phtIKeYm5qbZKbplFQDmFIqvMFFulIs8UEyV9Oxt9mEp9mHl2AFBLAwQUAAAACADrZn1d8Q6p5T8AAABXAAAAGgAAAHhsL19yZWxzL3dvcmtib29rLnhtbC5yZWxzswlKzUksyczPK87ILCi2s0HmKnim2CoVeaaYKCmEJBalp5bYKpXnF2UXZ6SmlhTrgykTvYrcHCV9Oxt9VHMAUEsDBBQAAAAIAOtmfV3HpvVhNQAAAFAAAAAUAAAAeGwvc2hhcmVkU3RyaW5ncy54bWyzKS4usbMpzrSzKbFzyU9WKEpNs9EHiuiDhEC4CCQTkF9ckpoCkSiCiink58EFwKr1QUYBAFBLAwQUAAAACADrZn1dJ4VGg3AAAADFAAAAGAAAAHhsL3dvcmtzaGVldHMvc2hlZXQ0LnhtbF2OUQqAIBBErxJeYFWir20hqhN0AhEhKQp0qetnEiV9LcPMvB0897DE2TkmzGcwbAjDfhLaKrSiU6LiVkRBeJBEOAjBPl5feur1ILcLhM4xv61+cxOHFPeRkGmUqZQewy0/qs68utFS/5hQTIRv+QVQSwECFAMUAAAACADrZn1dd3b2GEkAAABaAAAADwAAAAAAAAAAAAAAgAEAAAAAeGwvd29ya2Jvb2sueG1sUEsBAhQDFAAAAAgA62Z9XfEOqeU/AAAAVwAAABoAAAAAAAAAAAAAAIABdgAAAHhsL19yZWxzL3dvcmtib29rLnhtbC5yZWxzUEsBAhQDFAAAAAgA62Z9Xcem9WE1AAAAUAAAABQAAAAAAAAAAAAAAIAB7QAAAHhsL3NoYXJlZFN0cmluZ3MueG1sUEsBAhQDFAAAAAgA62Z9XSeFRoNwAAAAxQAAABgAAAAAAAAAAAAAAIABVAEAAHhsL3dvcmtzaGVldHMvc2hlZXQ0LnhtbFBLBQYAAAAABAAEAA0BAAD6AQAAAAA="))
        let table = try EvidenceTableReader.workbook(workbook)
        #expect(table.columns == ["Doc ref", "", "Posted on"])
        #expect(table.preview == [["E01", "", "46202"]])
        #expect(throws: EvidenceFailure.self) { try EvidenceTableReader.workbook(Data("broken".utf8)) }
    }

    /// Apple’s PDF text layer reads both real pages, and the fingerprint covers the immutable original.
    @MainActor @Test func twoPagePDF() async throws {
        let folder = try temporaryDirectory()
        defer { try? FileManager.default.removeItem(at: folder) }
        let url = folder.appending(path: "Source.pdf")
        let renderer = UIGraphicsPDFRenderer(bounds: CGRect(x: 0, y: 0, width: 612, height: 792))
        try renderer.writePDF(to: url) { context in
            for name in ["Invoice: JX-19", "Vendor: Example"] {
                context.beginPage()
                (name as NSString).draw(at: CGPoint(x: 30, y: 60), withAttributes: [.font: UIFont.systemFont(ofSize: 16)])
            }
        }
        let read = await Task.detached { EvidenceExtractor.read(url, ext: "pdf") }.value
        #expect(read.outcome == .extracted)
        #expect(read.fields.contains { $0.label == "Pages" && $0.value == "2" })
        #expect(read.text.contains("JX-19") && read.text.contains("Vendor"))
        #expect(read.digest?.count == 64)
    }

    /// Persists intermediate draft, rejects duplicate mappings, and restores saved originals across accounts and launches.
    @MainActor @Test func accountPartitionedLifecycle() async throws {
        let root = try temporaryDirectory()
        defer { try? FileManager.default.removeItem(at: root) }
        let url = root.appending(path: "general-ledger.csv")
        try Data("Doc ref,Posted on\nABC-01,2025-08-01\n".utf8).write(to: url)
        let work = EvidenceWorkspace(root: root.appending(path: "accounts"))
        work.setAccount("User-A@Example.test")
        let staged = try work.stage(url, batch: UUID(), label: "Initial bundle")
        #expect(staged.role == .ledger)
        var draft = CaseDraft()
        draft.step = 3; draft.details.client = "Synthetic A"; draft.files = [staged]
        try work.saveDraft(draft)
        let reopened = EvidenceWorkspace(root: root.appending(path: "accounts"))
        reopened.setAccount("user-a@example.test")
        let pending = try #require(reopened.index.draft?.files.first)
        #expect(pending.id == staged.id && pending.read.outcome == .queued)
        let file = try await reopened.extract(pending, verb: "Extracted")
        var columns = LedgerColumn.choices(for: [file])
        #expect(columns.map(\.index) == [0,1])
        #expect(!LedgerColumn.complete(columns))
        for i in columns.indices { columns[i].confirmed = true }
        var duplicated = columns; duplicated[1].index = 0
        #expect(!LedgerColumn.complete(duplicated))
        try reopened.openCase(draft.details, files: [file], mappings: columns)
        #expect(reopened.isImported && reopened.caseTitle == "Synthetic A")
        #expect(reopened.index.draft == nil)
        let first = try #require(reopened.localFiles.first)
        #expect(first.read.fields.filter(\.confirmed).count == 2)
        let firstURL = try reopened.url(for: first.current)
        #expect(try Data(contentsOf: firstURL) == Data(contentsOf: url))
        reopened.setAccount("user-b@example.test")
        #expect(reopened.localFiles.isEmpty && reopened.index.cases.isEmpty && reopened.index.draft == nil)
        #expect(try !FileManager.default.fileExists(atPath: reopened.url(for: first.current).path))
        #expect(throws: EvidenceFailure.self) { try reopened.add([file]) }
        #expect(throws: EvidenceFailure.self) { try reopened.openCase(draft.details, files: [file], mappings: columns) }
        reopened.setAccount(nil)
        #expect(reopened.selectedFileID == nil && reopened.localFiles.isEmpty)
        reopened.setAccount("user-a@example.test")
        #expect(reopened.localFiles.first?.id == file.id)
        try reopened.queueVersion(for: file.id, from: nil)
        await reopened.finishQueued()
        #expect(reopened.localFiles.first?.read.fields.filter(\.confirmed).count == 2)
        let changed = root.appending(path: "ledger-v2.csv")
        try Data("Different,Dates\n002,2026-01-01\n".utf8).write(to: changed)
        let second = try reopened.stage(changed, batch: file.batch, label: file.batchName)
        try reopened.queueVersion(for: file.id, from: second)
        await reopened.finishQueued()
        let latest = try #require(reopened.localFiles.first)
        #expect(latest.versions.count == 2 && latest.current.filename == "ledger-v2.csv")
        let retainedConfirmations = latest.read.fields.filter(\.confirmed)
        #expect(retainedConfirmations.isEmpty)
        #expect(latest.history.map(\.title).contains("New version"))
        #expect(try Data(contentsOf: firstURL) == Data(contentsOf: url))
    }

    /// The published release route can address only the gateway's identifiers and page numbers.
    @MainActor @Test func releaseRoutes() throws {
        let id = String(repeating: "a", count: 24)
        let url = try ReleaseGateway.url(for: id, page: 9)
        #expect(AuthScope.isAuthHost(url))
        #expect(url.path == "/workbench/api/datasets/final/released/\(id)/image/9")
        #expect(throws: EvidenceFailure.self) { try ReleaseGateway.url(for: "../invalid") }
        #expect(throws: EvidenceFailure.self) { try ReleaseGateway.url(for: id, page: 100) }
        #expect(EvidenceRole.classify("unknown.csv") == nil)
        #expect(EvidenceRole.classify("Delegations-of-authority.csv") != nil)
        #expect(EvidenceRole.classify("photo.jpg") == .document)
    }

    /// Duplicate GET responses do not duplicate an exhibit; only source-matched readings become citations.
    @Test func heldCatalog() throws {
        let detail = try JSONDecoder().decode(LeadDetail.self, from: fixture("lead-L-a91c4e02"))
        let files = EvidenceCatalog.heldFiles([detail,detail])
        #expect(files.count == detail.documents.count)
        let held = files.compactMap { file -> HeldEvidence? in if case .held(let evidence) = file { return evidence }; return nil }
        let candidate = held.first { $0.modelRead }
        let modelRead = try #require(candidate)
        #expect(modelRead.quotes.allSatisfy { $0.documentId == modelRead.meta.documentId })
        #expect(modelRead.uses.map(\.id) == [detail.leadId])
    }

    /// Confirms that the gateway reads real manifest and document shapes through the injected transport.
    @MainActor @Test func releasePayloads() async throws {
        let id = String(repeating: "b", count: 24)
        let transport = ReleaseFixtureTransport(recordId: id)
        let auth = AuthService(tokenStore: ReleaseFixtureToken(), transport: transport)
        let files = try await ReleaseGateway.files(auth: auth)
        #expect(files.count == 1 && files[0].path == "records/catalog.csv")
        let source = try await ReleaseGateway.source(id, auth: auth)
        guard case .table(let table) = source.view else { Issue.record("Expected release table"); return }
        #expect(table.columns == ["A"] && table.rows == [["101"]])
        let calls = await transport.paths
        #expect(calls == ["/workbench/api/datasets/final/released", "/workbench/api/datasets/final/released/\(id)"])
    }

    /// Supplies one independent sandbox per test without accessing a shared signed-in account.
    private func temporaryDirectory() throws -> URL {
        let url = FileManager.default.temporaryDirectory.appending(path: UUID().uuidString)
        try FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
        return url
    }
}

/// In-process release server. No URL is dispatched to a network transport.
private actor ReleaseFixtureTransport: HTTPTransport {
    let recordId: String
    var paths: [String] = []
    /// Selects the record served by this in-process release fixture.
    init(recordId: String) { self.recordId = recordId }
    /// Records the requested route and returns the synthetic manifest or document as JSON.
    func response(for request: URLRequest) async throws -> (Data, URLResponse) {
        let url = try #require(request.url)
        paths.append(url.path)
        let payload: [String:Any]
        if url.path.hasSuffix("/released") {
            payload = ["files": [["id":recordId,"path":"records/catalog.csv","title":"Catalog","bytes":6,"sha256":"","format":"csv"]]]
        } else {
            payload = ["document_id":recordId,"entry_number":"","filename":"catalog.csv","content_type":"text/csv","sha256":"",
                       "view":["kind":"table","columns":["A"],"rows":[["101"]]]]
        }
        return (try JSONSerialization.data(withJSONObject: payload),
                try #require(HTTPURLResponse(url: url,statusCode: 200,httpVersion: nil,headerFields: nil)))
    }
}
private struct ReleaseFixtureToken: TokenStore {
    /// Returns an empty token store for the fixture transport.
    func read() throws -> String? { nil }
    /// Accepts fixture writes without persisting credentials.
    func save(_ token: String) throws {}
    /// Leaves the fixture token store empty.
    func delete() throws {}
}
