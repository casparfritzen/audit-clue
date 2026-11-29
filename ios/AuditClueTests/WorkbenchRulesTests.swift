// WorkbenchRulesTests.swift
// Checks the ported client rules: draft eligibility, Final wording ("filed (pending)", never
// "proven"), queue lanes, quote matching, mail-thread parsing, pull notices, and the tray's
// 10-draft cap and receipt settlement.

import Foundation
import Testing
@testable import AuditClue

private func lead(_ name: String) throws -> LeadDetail {
    try JSONDecoder().decode(LeadDetail.self, from: fixture(name))
}

@Suite("Workbench rules")
struct WorkbenchRulesTests {
    @Test func `Final wording never says proven`() {
        for chip in [QueueChip.noDocs, .docsHeld, .actorNamed, .inTray, .accused, .correct, .wrong, .lookalike, .unknown] {
            #expect(!Semantics.queueChip(chip, dataset: .final).label.lowercased().contains("proven"))
        }
        #expect(Semantics.receipt(.recorded, dataset: .final).label == "Filed (pending)")
        #expect(Semantics.claim(.recorded, dataset: .final).label == "Filed (pending)")
        #expect(Semantics.queueChip(.accused, dataset: .final).label == "Filed (pending)")
        #expect(Semantics.actorWord(.final) == "named")
        #expect(Semantics.receipt(.recorded, dataset: .practice).label == "Recorded")
    }

    @Test func `blocking check failure routes scheme to review and forces override`() throws {
        let trap = try lead("lead-L-c82e7a11")
        let reading = try #require(trap.reading)
        let blocking = DraftRules.failedBlockingChecks(reading)
        #expect(blocking.contains { $0.code == "ACTOR_IN_DOCUMENTS" })
        #expect(LeadRules.lane(trap.summary, leadClaims: trap.claims, standing: nil, inTray: false, reading: reading) == .review)
    }

    @Test func `no reading means draft locked with a plain reason`() {
        let result = DraftRules.evaluate(nil)
        #expect(!result.eligible)
        #expect(result.unmet == ["No reading yet"])
    }

    @Test func `unheld scheme sits in needs documents`() throws {
        let cutoff = try lead("lead-L-b40f19d3")
        #expect(cutoff.documents.isEmpty)
        #expect(LeadRules.lane(cutoff.summary, leadClaims: [], standing: nil, inTray: false, reading: nil) == .docs)
        #expect(LeadRules.actorSubtitle(cutoff.summary, lane: .docs, inTray: false) == "No one yet")
    }

    @Test func `reasoning bounds follow the contract`() {
        #expect(DraftRules.reasoningState(String(repeating: "a", count: 49)).state == .short)
        #expect(DraftRules.reasoningState(String(repeating: "a", count: 50)).state == .ok)
        #expect(DraftRules.reasoningState(String(repeating: "a", count: 4001)).state == .long)
    }

    @Test func `quote split marks exact substrings only`() {
        let quote = IndexedQuote(quote: ReadingQuote(documentId: "d", text: "IN846823", supports: .actor, verified: .textMatch), index: 3)
        let segments = Highlight.split("Pay IN846823 today, IN846823 again", quotes: [quote])
        #expect(segments.filter { $0.quoteIndex == 3 }.count == 2)
        #expect(segments.map(\.text).joined() == "Pay IN846823 today, IN846823 again")
        #expect(Highlight.split("nothing here", quotes: [quote]) == [TextSegment(text: "nothing here", quoteIndex: nil)])
    }

    @Test func `row match collapses whitespace and joins cells`() {
        let quote = IndexedQuote(quote: ReadingQuote(documentId: "d", text: "Callum E. Northwood (685615)", supports: .actor, verified: .textMatch), index: 0)
        #expect(Highlight.rowMatches(["2025-11-12", "Callum E.  Northwood (685615)"], quotes: [quote]) == [0])
        #expect(Highlight.rowMatches(["Mei P. Hartson"], quotes: [quote]).isEmpty)
    }

    @Test func `display names and exhibit letters`() {
        #expect(DocHelpers.displayName("entry_correspondence-33450.html") == "Correspondence")
        #expect(DocHelpers.displayName("account_holder-ACCT-785719231206.html") == "Account holder")
        #expect(DocHelpers.exhibitLetter(0) == "A")
        #expect(DocHelpers.exhibitLetter(26) == "27")
        #expect(DocHelpers.personLabel("Callum E. Northwood (685615)").id == "685615")
    }

    @Test func `delivery unknown pull notice asks to reconcile`() {
        let notice = WorkbenchStore.notice(from: .deliveryUnknown("x"), entryNumber: "GJ-1")
        #expect(notice.needsReconcile)
        #expect(notice.title.contains("Delivery unknown"))
        let locked = WorkbenchStore.notice(from: .http(status: 403, code: "locked", message: "m", body: nil), entryNumber: "GJ-1")
        #expect(locked.title == "Final PBC is locked · 0 units charged")
        #expect(!locked.needsReconcile)
    }

    @Test @MainActor func `tray caps at ten drafts and settles receipts`() {
        let tray = TrayStore()
        func draft(_ index: Int) -> AccusationDraft {
            AccusationDraft(name: "P\(index)", employeeId: "\(index)", transactionIds: ["GJ-\(index)"],
                            documentIds: ["d\(index)"], reasoning: String(repeating: "r", count: 60))
        }
        for index in 0..<10 {
            #expect(tray.add(.practice, leadId: "L-\(index)", leadTitle: "T", draft: draft(index), overridden: []) == .added)
        }
        #expect(tray.add(.practice, leadId: "L-10", leadTitle: "T", draft: draft(10), overridden: []) == .full)
        #expect(tray.add(.practice, leadId: "L-0", leadTitle: "T", draft: draft(0), overridden: []) == .replaced)
        let submitted = Array(tray.drafts(for: .practice).prefix(2))
        let receipts = [
            Receipt(index: 0, name: "P0", employeeId: "0", outcome: .correct, accusationId: "a", entriesMatched: 1, entriesCited: 1, message: ""),
            Receipt(index: 1, name: "P1", employeeId: "1", outcome: .deliveryUnknown, accusationId: nil, entriesMatched: nil, entriesCited: 1, message: ""),
        ]
        tray.applyReceipts(.practice, submitted: submitted, receipts: receipts)
        #expect(tray.drafts(for: .practice).count == 9)
        #expect(tray.drafts(for: .practice).first?.lastOutcome == .deliveryUnknown)
        #expect(tray.drafts(for: .final).isEmpty)
    }

    @Test @MainActor func `Final has no mobile writes even when health reports no locks`() throws {
        let store = WorkbenchStore()
        var health = try #require(JSONSerialization.jsonObject(with: fixture("health")) as? [String: Any])
        health["locks"] = ["final_pbc": false, "final_accuse": false]
        let unlocked = try JSONDecoder().decode(HealthResponse.self, from: JSONSerialization.data(withJSONObject: health))
        let scheme = try lead("lead-L-a91c4e02")
        store.loadForPreview(health: unlocked, overview: nil, leads: nil, lead: scheme, dataset: .final)
        #expect(store.pbcLocked && store.accuseLocked)
        store.pullEntry(try #require(scheme.entries.first).entryNumber)
        #expect(store.pendingPull == nil)
        let tray = TrayStore()
        let draft = AccusationDraft(name: "Test", employeeId: "1", transactionIds: ["e"], documentIds: ["d"], reasoning: "Example")
        #expect(tray.add(.final, leadId: "L", leadTitle: "Scheme", draft: draft, overridden: []) == .unavailable)
    }

    @Test @MainActor func `phone quote selects its exhibit and tablet keeps checks beside it`() throws {
        let ui = WorkbenchUIState()
        let scheme = try lead("lead-L-a91c4e02")
        let reading = try #require(scheme.reading)
        let quote = try #require(Highlight.indexQuotes(reading).first)
        ui.isCompact = true
        ui.focusQuote(quote, lead: scheme, dataset: .practice)
        #expect(ui.tab(for: scheme, dataset: .practice) == .exhibits)
        #expect(ui.documentId(for: scheme, dataset: .practice) == quote.quote.documentId)
        ui.isCompact = false
        #expect(ui.tab(for: scheme, dataset: .practice) == .checks)
    }

    @Test @MainActor func `tray restores only the same account and origin and preserves uncertain delivery`() throws {
        let folder = FileManager.default.temporaryDirectory.appending(path: UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: folder) }
        let draft = AccusationDraft(name: "Test", employeeId: "1", transactionIds: ["e"], documentIds: ["d"],
                                    reasoning: "The reviewed documents and journal entries identify the same actor.")
        let first = TrayStore(directory: folder)
        first.setScope(account: "reviewer@example.com", backendURL: "https://one.example.com")
        #expect(first.add(.practice, leadId: "L", leadTitle: "Scheme", draft: draft, overridden: ["DISCLOSURE"]) == .added)
        let id = try #require(first.drafts(for: .practice).first?.id)
        #expect(first.markDeliveryUnknown(.practice, draftIds: [id]))

        let next = TrayStore(directory: folder)
        next.setScope(account: "other@example.com", backendURL: "https://one.example.com")
        #expect(next.drafts.isEmpty)
        next.setScope(account: "reviewer@example.com", backendURL: "https://two.example.com")
        #expect(next.drafts.isEmpty)
        next.setScope(account: "Reviewer@example.com", backendURL: "https://one.example.com")
        let restored = try #require(next.draft(for: .practice, leadId: "L"))
        #expect(restored.overridden == ["DISCLOSURE"] && restored.requiresReconciliation)
        #expect(next.add(.practice, leadId: "L", leadTitle: "Scheme", draft: draft, overridden: []) == .unavailable)
        next.applyReceipts(.practice, submitted: [restored], receipts: [])
        #expect(next.draft(for: .practice, leadId: "L")?.requiresReconciliation == true)
        next.setScope(account: nil, backendURL: "https://one.example.com")
        #expect(next.drafts.isEmpty && next.batches.isEmpty)
    }
    @Test func `claim reconciliation compares the employee and complete evidence sets`() {
        let draft = AccusationDraft(name: "Operator", employeeId: "P", transactionIds: ["a", "b"], documentIds: ["doc"], reasoning: "Review")
        func claim(_ entries: [String], _ documents: [String], employee: String = "P", status: ClaimStatus = .recorded) -> Claim {
            Claim(accusationId: "claim", name: "Operator", employeeId: employee, transactionIds: entries,
                  documentIds: documents, status: status, submittedAt: nil, entriesMatched: nil, entriesCited: nil)
        }
        let exact = claim(["b", "a"], ["doc"])
        #expect(StandingClaimMatch.find(draft, in: [exact]) == .exact(exact))
        #expect(StandingClaimMatch.find(draft, in: [exact, exact]) == .ambiguous)
        #expect(StandingClaimMatch.find(draft, in: [claim(["a", "d"], ["doc"])]) == .ambiguous)
        #expect(StandingClaimMatch.find(draft, in: [claim(["a", "b"], ["other"])]) == .ambiguous)
        #expect(StandingClaimMatch.find(draft, in: [claim(["unrelated"], ["doc"])]) == .ambiguous)
        #expect(StandingClaimMatch.find(draft, in: [claim(["a", "b"], [])]) == .ambiguous)
        #expect(StandingClaimMatch.find(draft, in: [claim(["a", "b"], ["doc"], status: .unknown)]) == .ambiguous)
        #expect(StandingClaimMatch.find(draft, in: [claim(["a", "b"], ["doc"], employee: "Q")]) == .absent)
        #expect(StandingClaimMatch.find(draft, in: [claim(["a", "b"], ["doc"], status: .withdrawn)]) == .absent)
        #expect(StandingClaimMatch.find(draft, in: [claim(["other"], ["otherDoc"])]) == .absent)
    }

    @Test @MainActor func `validated receipts drive the live result saved history and tray settlement`() throws {
        let folder = FileManager.default.temporaryDirectory.appending(path: UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: folder) }
        let tray = TrayStore(directory: folder)
        tray.setScope(account: "test@example.com", backendURL: "https://one.example.com")
        for index in 0..<4 {
            let draft = AccusationDraft(name: "Reviewer \(index)", employeeId: "\(index)", transactionIds: ["e"], documentIds: ["d"], reasoning: "Example")
            #expect(tray.add(.practice, leadId: "L\(index)", leadTitle: "Scheme", draft: draft, overridden: []) == .added)
        }
        func receipt(_ index: Int, employee: String, id: String) -> Receipt {
            Receipt(index: index, name: "Receiver", employeeId: employee, outcome: .correct, accusationId: id,
                    entriesMatched: 1, entriesCited: 1, message: "Response")
        }
        let valid = receipt(1, employee: "1", id: "valid")
        let returned = [receipt(3, employee: "3", id: "duplicate-1"), valid, receipt(0, employee: "other", id: "wrong-actor"),
                        receipt(3, employee: "3", id: "duplicate-2"), receipt(5, employee: "0", id: "outside")]
        let result = tray.applyReceipts(.practice, submitted: tray.drafts(for: .practice), receipts: returned)
        #expect(result.rows.map(\.resolution) == [.employeeMismatch, .receipt(valid), .missing, .duplicate])
        #expect(result.receiptCount == 1 && result.notice != nil)
        #expect(tray.drafts(for: .practice).map(\.leadId) == ["L0", "L2", "L3"])
        let allUnresolved = tray.drafts(for: .practice).allSatisfy(\.requiresReconciliation)
        #expect(allUnresolved)

        let restored = TrayStore(directory: folder)
        restored.setScope(account: "test@example.com", backendURL: "https://one.example.com")
        #expect(restored.batches[.practice] == result)
        #expect(restored.drafts(for: .practice) == tray.drafts(for: .practice))
        let data = try Data(contentsOf: #require(restored.scope))
        let saved = String(decoding: data, as: UTF8.self)
        for rejectedID in ["duplicate-1", "duplicate-2", "wrong-actor", "outside"] {
            #expect(!saved.contains(rejectedID))
        }
    }

    @Test func `legacy receipt history without frozen identities never shows raw server outcomes`() throws {
        let old = #"{"receivedAt":0,"receipts":[{"index":8,"employee_id":"other","name":"Wrong person","outcome":"correct","accusation_id":"unverified","message":"wrong draft"}]}"#
        let result = try JSONDecoder().decode(ReceiptBatch.self, from: Data(old.utf8))
        #expect(result.rows.isEmpty && result.receiptCount == 0)
        #expect(result.notice != nil)
        let reencoded = try JSONEncoder().encode(result)
        #expect(!String(decoding: reencoded, as: UTF8.self).contains("unverified"))
        #expect(try JSONDecoder().decode(ReceiptBatch.self, from: reencoded) == result)
    }

}
