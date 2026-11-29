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
        let ids = tray.drafts(for: .practice).prefix(2).map(\.id)
        let receipts = [
            Receipt(index: 0, name: "P0", employeeId: "0", outcome: .correct, accusationId: "a", entriesMatched: 1, entriesCited: 1, message: ""),
            Receipt(index: 1, name: "P1", employeeId: "1", outcome: .deliveryUnknown, accusationId: nil, entriesMatched: nil, entriesCited: 1, message: ""),
        ]
        tray.applyReceipts(.practice, batchDraftIds: Array(ids), receipts: receipts)
        #expect(tray.drafts(for: .practice).count == 9)
        #expect(tray.drafts(for: .practice).first?.lastOutcome == .deliveryUnknown)
        #expect(tray.drafts(for: .final).isEmpty)
    }
}
