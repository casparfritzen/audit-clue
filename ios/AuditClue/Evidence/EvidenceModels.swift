// EvidenceModels.swift
// Local case metadata and bounded previews. Source bytes live under opaque IDs, independent of display names.
import Foundation

enum EvidenceRole: String, Codable, CaseIterable, Identifiable {
    case ledger = "General ledger", staff = "Staff directory", supplier = "Supplier master", customer = "Customer master"
    case authority = "Authority matrix", delegation = "Delegations", disclosure = "Conflict disclosures", access = "Access rights"
    case item = "Item master", opening = "Opening items", trial = "Trial balance", record = "Other corporate record", document = "Supporting document"
    var id: Self { self }
    var isRecord: Bool { self != .document && self != .ledger }

    /// Unknown tables need operator classification; documents can be identified by format.
    static func classify(_ name: String) -> Self? {
        let ext = (name as NSString).pathExtension.lowercased()
        guard ["csv","gz","xlsx","tsv"].contains(ext) else { return .document }
        let patterns: [(Self, String)] = [
            (.ledger, "ledger|journal|gl"), (.staff, "staff|employees?|personnel"), (.supplier, "suppliers?|vendors?"),
            (.customer, "customers?"), (.authority, "authority"), (.delegation, "delegations?"),
            (.disclosure, "disclosures?|conflicts?"), (.access, "access"), (.item, "item master|inventory|sku"),
            (.opening, "opening"), (.trial, "trial balance|tb")
        ]
        let words = name.lowercased().replacingOccurrences(of: "[^a-z0-9]+", with: " ", options: .regularExpression)
        return patterns.first { words.range(of: "\\b(?:\($0.1))\\b", options: .regularExpression) != nil }?.0
    }
}

enum FileOutcome: String, Codable { case queued, extracted, recognized, partial, empty, failed }
struct EvidenceField: Codable, Hashable {
    var label: String
    var value: String
    var confidence: Float?
    var confirmed = false
}
struct EvidenceRead: Codable, Equatable {
    var outcome: FileOutcome = .queued
    var summary = "Queued for extraction"
    var parser: String?
    var fields: [EvidenceField] = []
    var columns: [String] = []
    var preview: [[String]] = []
    var rows = 0
    var text = ""
    var digest: String?
}
struct EvidenceEvent: Identifiable, Codable, Equatable {
    var id = UUID()
    var date = Date()
    let title: String
    let detail: String
}
struct SourceVersion: Codable, Identifiable, Equatable {
    let id: UUID
    let filename: String
    let bytes: Int
    let date: Date
    var ext: String { (filename as NSString).pathExtension.lowercased() }
}
struct LocalEvidence: Codable, Identifiable, Equatable {
    var id = UUID()
    var role: EvidenceRole?
    var versions: [SourceVersion]
    var current: SourceVersion { versions[versions.count - 1] }
    var batch: UUID
    var batchName: String
    var read = EvidenceRead()
    var history: [EvidenceEvent]
    var date: Date { history.first?.date ?? current.date }
}
struct LocalCase: Codable, Identifiable, Equatable {
    var id = UUID()
    var client = ""
    var fiscalYearEnd = Calendar.current.date(from: DateComponents(year: 2025, month: 12, day: 31)) ?? Date()
    var currency = "USD"
    var reference = ""
}
struct CaseDraft: Codable, Equatable {
    var step = 1
    var details = LocalCase()
    var files: [LocalEvidence] = []
    var mappings: [LedgerColumn] = []
    var start: Date?
    var finish: Date?
}
struct EvidenceIndex: Codable {
    var draft: CaseDraft?
    var selected = DatasetKey.practice.rawValue
    var cases: [LocalCase] = []
    var files: [String: [LocalEvidence]] = [:]
}
struct EvidenceFailure: LocalizedError {
    let errorDescription: String?
    /// Retains the reason a file or case operation could not complete.
    init(_ message: String) { errorDescription = message }
}
enum IntakeBounds {
    static let fileBytes = 64 * 1024 * 1024
    static let caseBytes = 256 * 1024 * 1024
    static let fileCount = 100
    static let expandedBytes = 192 * 1024 * 1024
    static let previewRows = 16
    static let cellBytes = 128 * 1024
    static let maxColumns = 256
    static let textPreview = 24_000
    static let supported = Set(["csv","tsv","xlsx","gz","pdf","jpg","jpeg","png","heic","heif","tif","tiff","eml","txt","html","htm"])
}

/// Operator-selected mappings are tied to source indices so duplicate labels retain their identity.
struct LedgerColumn: Identifiable, Hashable, Codable {
    enum Target: String, CaseIterable, Codable {
        case entry = "Entry number", date = "Posting date"
        var aliases: Set<String> {
            switch self {
            case .entry: ["entry no", "entry id", "doc ref", "transaction id", "journal id"]
            case .date: ["posted on", "posting dt", "post date", "entry date"]
            }
        }
    }
    let fileID: UUID
    let target: Target
    let filename: String
    let columns: [String]
    var id: String { "\(fileID):\(target.rawValue)" }
    var index: Int
    var confirmed = false

    /// Creates one mapping for each required field in every readable ledger.
    static func choices(for files: [LocalEvidence]) -> [Self] {
        files.filter { $0.role == .ledger && $0.read.rows > 0 }.flatMap { file in
            let columns = file.read.columns
            let normalized = columns.map { $0.lowercased().components(separatedBy: CharacterSet.alphanumerics.inverted).filter { !$0.isEmpty }.joined(separator: " ") }
            return Target.allCases.map { target in
                let exact = normalized.indices.filter { normalized[$0] == target.rawValue.lowercased() }
                let alternatives = normalized.indices.filter { target.aliases.contains(normalized[$0]) }
                let possible = exact.isEmpty ? alternatives : exact
                return Self(fileID: file.id, target: target, filename: file.current.filename, columns: columns,
                            index: possible.count == 1 ? possible[0] : -1)
            }
        }
    }

    /// Verifies every selected column exists and distinct roles use distinct source columns.
    static func complete(_ choices: [Self]) -> Bool {
        !choices.isEmpty && choices.allSatisfy { $0.confirmed && $0.columns.indices.contains($0.index) && !$0.columns[$0.index].isEmpty }
            && Set(choices.map { "\($0.fileID):\($0.index)" }).count == choices.count
    }
}
