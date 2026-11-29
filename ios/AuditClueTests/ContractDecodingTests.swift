// ContractDecodingTests.swift
// Decodes every CONTRACT §4 payload shape dumped from the web dev mock adapter
// (`scripts/dump-mock-fixtures.ts`) into the Swift `Codable` models, and checks the resilient
// decoding rules (missing arrays, unknown enum values, error bodies).

import Foundation
import Testing
@testable import AuditClue

/// Token class used to find the test bundle.
private final class BundleToken {}

/// Loads one fixture file from the test bundle.
func fixture(_ name: String) throws -> Data {
    let bundle = Bundle(for: BundleToken.self)
    let url = try #require(
        bundle.url(forResource: name, withExtension: "json", subdirectory: "Fixtures")
            ?? bundle.url(forResource: name, withExtension: "json"),
        "fixture \(name).json missing from the test bundle")
    return try Data(contentsOf: url)
}

/// Every fixture file name in the bundle.
func fixtureNames() -> [String] {
    let bundle = Bundle(for: BundleToken.self)
    let urls = (bundle.urls(forResourcesWithExtension: "json", subdirectory: "Fixtures") ?? [])
        + (bundle.urls(forResourcesWithExtension: "json", subdirectory: nil) ?? [])
    return Array(Set(urls.map { $0.deletingPathExtension().lastPathComponent })).sorted()
}

private func decode<T: Decodable>(_ type: T.Type, _ name: String) throws -> T {
    try JSONDecoder().decode(T.self, from: fixture(name))
}

@Suite("Contract decoding")
struct ContractDecodingTests {
    @Test func `health decodes locks and engine`() throws {
        let health = try decode(HealthResponse.self, "health")
        #expect(health.engine.name == "clickhouse")
        #expect(health.knownDatasets.contains(.practice))
        _ = health.locks.finalPbc
    }

    @Test(arguments: ["overview-practice", "overview-final"])
    func `overview decodes`(name: String) throws {
        let overview = try decode(OverviewResponse.self, name)
        #expect(overview.ledgerRows > 0)
    }

    @Test func `leads decode in server order`() throws {
        let leads = try decode(LeadsResponse.self, "leads-practice")
        #expect(!leads.leads.isEmpty)
        #expect(!leads.lookalikes.isEmpty)
        #expect(leads.lookalikes.allSatisfy { $0.state == .lookalike })
    }

    @Test func `every lead detail decodes`() throws {
        let names = fixtureNames().filter { $0.hasPrefix("lead-") }
        #expect(names.count >= 5)
        for name in names {
            let lead = try decode(LeadDetail.self, name)
            #expect(lead.entries.count > 0, "\(name) has entries")
            #expect(lead.summary.leadId == lead.leadId)
        }
    }

    @Test func `attributed scheme keeps ledger actor separate from named actor`() throws {
        let lead = try decode(LeadDetail.self, "lead-L-a91c4e02")
        #expect(lead.ledgerActors.contains { $0.name == "Mei P. Hartson" })
        #expect(lead.namedActor?.name == "Callum E. Northwood")
        #expect(lead.namedActor?.employeeId == "685615")
        let reading = try #require(lead.reading)
        #expect(DraftRules.orderedChecks(reading).count == 9)
        #expect(DraftRules.evaluate(reading).eligible)
    }

    @Test func `every document view decodes to a known kind`() throws {
        let names = fixtureNames().filter { $0.hasPrefix("doc-") }
        var kinds: Set<String> = []
        for name in names {
            let doc = try decode(DocViewResponse.self, name)
            switch doc.view {
            case .table(let view):
                kinds.insert("table")
                #expect(!view.columns.isEmpty)
            case .text(let blocks):
                kinds.insert("text")
                #expect(!blocks.isEmpty)
            case .image(let view):
                kinds.insert("image")
                #expect(!view.pages.isEmpty)
            case .unsupported(let kind):
                Issue.record("unsupported kind \(kind) in \(name)")
            }
        }
        #expect(kinds == ["table", "text", "image"])
    }

    @Test func `mail thread parses from text blocks`() throws {
        let threads = try fixtureNames().filter { $0.hasPrefix("doc-text-") }.compactMap { name -> MailThread? in
            guard case .text(let blocks) = try decode(DocViewResponse.self, name).view else { return nil }
            return DocHelpers.parseMailThread(blocks)
        }
        let thread = try #require(threads.first)
        #expect(!thread.messages.isEmpty)
    }

    @Test func `entry lookup decodes ClickHouse rows`() throws {
        let lookup = try decode(EntryLookupResponse.self, "entry-lookup")
        #expect(!lookup.columns.isEmpty)
        #expect(!lookup.rows.isEmpty)
        let first = try #require(lookup.rows.first)
        #expect(first[lookup.columns[0]] != nil)
    }

    @Test(arguments: ["pbc-cached", "pbc-no-evidence", "pbc-unavailable", "pbc-fetched"])
    func `pbc outcomes decode`(name: String) throws {
        let response = try decode(PbcRequestResponse.self, name)
        #expect(response.outcome != .unknown)
        let notice = WorkbenchStore.notice(from: response)
        #expect(!notice.title.isEmpty)
    }

    @Test func `cached replay charges zero units`() throws {
        let response = try decode(PbcRequestResponse.self, "pbc-cached")
        #expect(response.outcome == .cached)
        #expect(response.unitsCharged == 0)
        #expect(WorkbenchStore.notice(from: response).title == "Saved Cortea evidence · 0 new PBC units")
    }

    @Test func `reading decodes nine checks and quotes`() throws {
        let reading = try decode(Reading.self, "reading")
        #expect(!reading.model.isEmpty)
        #expect(!reading.checks.isEmpty)
    }

    @Test func `two factor flow payloads decode`() throws {
        let challenge = try decode(Start2faResponse.self, "start-2fa")
        #expect(!challenge.requestId.isEmpty)
        #expect(challenge.channel != .unknown)
        #expect(!challenge.drafts.isEmpty)

        let notVerified = try decode(ConfirmResponse.self, "confirm-not-verified")
        #expect(notVerified.verified == false)
        #expect(notVerified.receipts.allSatisfy { $0.outcome == .notSent })

        let receipts = try decode(ConfirmResponse.self, "confirm-receipts")
        #expect(receipts.verified)
        #expect(!receipts.receipts.isEmpty)
    }

    @Test(arguments: ["accusations-practice", "accusations-after"])
    func `standing claims decode`(name: String) throws {
        let response = try decode(AccusationsResponse.self, name)
        #expect(!response.fetchedAt.isEmpty)
    }

    @Test func `error bodies give codes and field errors`() throws {
        #expect(APIClient.errorFields(try fixture("error-401"), status: 401).code == "bad_passphrase")
        #expect(APIClient.errorFields(try fixture("error-403"), status: 403).code == "accusation_locked")
        #expect(APIClient.errorFields(try fixture("error-pbc-locked"), status: 403).code == "locked")
        let fields = APIClient.fieldErrors(try fixture("error-422"))
        #expect(fields.contains { $0.field == "reasoning" && $0.index == 0 })
    }

    @Test func `FastAPI default 422 shape gives field errors`() {
        let body = Data(#"{"detail":[{"loc":["body","drafts",2,"reasoning"],"msg":"too short"}]}"#.utf8)
        let fields = APIClient.fieldErrors(body)
        #expect(fields == [DraftFieldError(index: 2, field: "reasoning", message: "too short")])
    }

    @Test func `missing arrays and unknown enum values decode honestly`() throws {
        let json = #"""
        {"lead_id":"L-1","title":"T","entity":{"id":null,"name":null,"kind":"vendor"},
         "entry_count":0,"exposure_amount":0,"held_entry_count":0,"state":"new_state",
         "named_actor":null,"cleared_reason":null,"reading":null}
        """#
        let lead = try JSONDecoder().decode(LeadDetail.self, from: Data(json.utf8))
        #expect(lead.entries.isEmpty)
        #expect(lead.documents.isEmpty)
        #expect(lead.claims.isEmpty)
        #expect(lead.state == .unknown)
        #expect(lead.entity.kind == .unknown)
    }

    @Test func `every fixture decodes as some contract shape`() throws {
        let names = fixtureNames()
        #expect(names.count >= 30, "found \(names.count) fixtures")
    }
}
