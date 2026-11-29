// EvidenceWorkspace.swift
// Account-partitioned case index, immutable file versions, transactional imports and local extraction.
import Foundation
import CryptoKit
import Observation

@MainActor @Observable
final class EvidenceWorkspace {
    private let root: URL
    private(set) var accountKey: String?
    private(set) var index = EvidenceIndex()
    var selectedFileID: String?
    var message: String?
    private(set) var loadFailure: String?
    private(set) var catalog = EvidenceCatalog()
    @ObservationIgnored private var processing = Set<String>()
    @ObservationIgnored private var generation = UUID()
    @ObservationIgnored private var catalogGeneration = UUID()
    var selectedCase: LocalCase? { index.cases.first { $0.id.uuidString == index.selected } }
    var isImported: Bool { selectedCase != nil }
    var caseTitle: String { selectedCase?.client ?? (index.selected == "final" ? "Final" : "Practice") }
    var localFiles: [LocalEvidence] { index.files[index.selected] ?? [] }
    var scopeKey: String { "\(accountKey ?? "")/\(index.selected)" }
    var directory: URL? { accountKey.map { root.appending(path: $0, directoryHint: .isDirectory) } }

    /// Test roots can be injected without changing the application store.
    init(root: URL? = nil) {
        self.root = root ?? URL.applicationSupportDirectory.appending(path: "Evidence", directoryHint: .isDirectory)
    }

    /// Drops all visible state on identity changes, then restores only this account's manifest.
    func setAccount(_ identity: String?) {
        let normalized = identity?.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() ?? ""
        let key = normalized.isEmpty ? nil : SHA256.hash(data: Data(normalized.utf8)).map { String(format: "%02x", $0) }.joined()
        guard accountKey != key else { return }
        generation = UUID()
        accountKey = key
        index = .init(); catalog = .init(); selectedFileID = nil; message = nil; loadFailure = nil; processing.removeAll()
        guard var folder = directory else { return }
        do {
            try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true,
                                                   attributes: [.protectionKey: FileProtectionType.completeUntilFirstUserAuthentication])
            var resource = URLResourceValues()
            resource.isExcludedFromBackup = true
            try folder.setResourceValues(resource)
            let metadata = folder.appending(path: "index.json")
            if FileManager.default.fileExists(atPath: metadata.path) {
                index = try JSONDecoder().decode(EvidenceIndex.self, from: Data(contentsOf: metadata))
                let allFiles = index.files.values.flatMap { $0 } + (index.draft?.files ?? [])
                guard allFiles.allSatisfy({ !$0.versions.isEmpty }), (1...4).contains(index.draft?.step ?? 1) else {
                    throw EvidenceFailure("Incomplete saved case or file history.")
                }
            }
        } catch {
            index = .init()
            loadFailure = "Couldn’t open the saved evidence library. \(error.localizedDescription)"
            message = loadFailure
        }
    }

    /// Drops server-backed selections and outstanding catalog responses when the configured origin changes.
    func backendChanged() {
        catalogGeneration = UUID()
        selectedFileID = nil
        catalog = .init()
    }

    /// Restores a saved server dataset. Imported cases have their own local workbench.
    func restoreDataset(store: WorkbenchStore) {
        if let dataset = DatasetKey(rawValue: index.selected) { store.switchDataset(dataset) }
    }

    /// Switches only after the selected case is durably recorded.
    func selectDataset(_ dataset: DatasetKey, store: WorkbenchStore) {
        do { try select(dataset.rawValue); store.switchDataset(dataset) } catch { message = error.localizedDescription }
    }

    /// Selects a stored local engagement and invalidates the previous catalog.
    func selectImported(_ id: UUID) throws {
        guard index.cases.contains(where: { $0.id == id }) else { throw EvidenceFailure("Case unavailable.") }
        try select(id.uuidString)
    }

    /// Persists the selected case and clears the previous file selection and remote catalog.
    private func select(_ id: String) throws {
        var next = index
        next.selected = id
        try save(next)
        selectedFileID = nil; catalog = .init()
    }

    /// All case/file mutations first replace the disk manifest atomically.
    private func save(_ next: EvidenceIndex) throws {
        guard loadFailure == nil, let directory else { throw EvidenceFailure(loadFailure ?? "Sign in to save evidence.") }
        let bytes = try JSONEncoder().encode(next)
        try bytes.write(to: directory.appending(path: "index.json"), options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
        index = next
    }

    /// Files are addressed only by generated IDs; display names are never interpreted as paths.
    func url(for version: SourceVersion) throws -> URL {
        guard let directory else { throw EvidenceFailure("Sign in to read evidence.") }
        return directory.appending(path: version.id.uuidString)
    }

    /// Validates and copies a security-scoped or temporary URL before its picker grant expires.
    func stage(_ source: URL, name: String? = nil, batch: UUID, label: String) throws -> LocalEvidence {
        guard loadFailure == nil, accountKey != nil else { throw EvidenceFailure(loadFailure ?? "Sign in to import evidence.") }
        let secured = source.startAccessingSecurityScopedResource()
        defer { if secured { source.stopAccessingSecurityScopedResource() } }
        let values = try source.resourceValues(forKeys: [.isRegularFileKey,.isSymbolicLinkKey,.fileSizeKey])
        let filename = (name ?? source.lastPathComponent) as NSString
        guard values.isRegularFile == true, values.isSymbolicLink != true, let bytes = values.fileSize, bytes > 0,
              bytes <= IntakeBounds.fileBytes, IntakeBounds.supported.contains(filename.pathExtension.lowercased()) else {
            throw EvidenceFailure("Choose a supported file between 1 byte and 64 MB.")
        }
        let version = SourceVersion(id: UUID(), filename: filename.lastPathComponent, bytes: bytes, date: Date())
        let destination = try url(for: version)
        try FileManager.default.copyItem(at: source, to: destination)
        do {
            guard try destination.resourceValues(forKeys: [.fileSizeKey]).fileSize == bytes else { throw EvidenceFailure("The source changed during import.") }
            try FileManager.default.setAttributes([.protectionKey: FileProtectionType.completeUntilFirstUserAuthentication], ofItemAtPath: destination.path)
        } catch { try? FileManager.default.removeItem(at: destination); throw error }
        return LocalEvidence(role: .classify(version.filename), versions: [version], batch: batch, batchName: label,
                             history: [.init(title: label == "Initial bundle" ? "Initial bundle imported" : "Uploaded", detail: version.filename)])
    }

    /// Removes only uncommitted originals owned by this account.
    func discard(_ files: [LocalEvidence]) {
        let saved = Set((index.files.values.flatMap { $0 } + (index.draft?.files ?? [])).flatMap { $0.versions.map(\.id) })
        for version in files.flatMap(\.versions) where !saved.contains(version.id) {
            if let url = try? url(for: version) { try? FileManager.default.removeItem(at: url) }
        }
    }

    /// Verifies file and byte budgets including preserved prior versions.
    static func validate(_ files: [LocalEvidence]) throws {
        guard files.count <= IntakeBounds.fileCount else { throw EvidenceFailure("A case can contain up to 100 files.") }
        guard files.flatMap(\.versions).reduce(0, { $0 + $1.bytes }) <= IntakeBounds.caseBytes else {
            throw EvidenceFailure("This case exceeds the 256 MB storage limit.")
        }
    }

    /// An asynchronous picker or review can commit only originals that exist in the current account.
    private func verifyOriginals(_ versions: [SourceVersion]) throws {
        for version in versions {
            let source = try url(for: version)
            guard (try? source.resourceValues(forKeys: [.fileSizeKey]).fileSize) == version.bytes else {
                throw EvidenceFailure("The original file is unavailable in this account.")
            }
        }
    }

    /// Reads a staged file on a background task without altering account or case state.
    func extract(_ file: LocalEvidence, verb: String) async throws -> LocalEvidence {
        let token = generation, scope = scopeKey
        let source = try url(for: file.current)
        let ext = file.current.ext
        let extraction = Task.detached(priority: .userInitiated) { EvidenceExtractor.read(source, ext: ext) }
        var result = await withTaskCancellationHandler {
            await extraction.value
        } onCancel: { extraction.cancel() }
        try Task.checkCancellation()
        guard token == generation, scope == scopeKey else { throw CancellationError() }
        let known = file.read.fields.filter { $0.confirmed && result.columns.contains($0.value) }
        result.fields += known
        var file = file
        file.read = result
        file.history.append(.init(title: result.outcome == .failed ? "Couldn’t be read" : verb, detail: [result.parser, result.summary].compactMap { $0 }.joined(separator: " · ")))
        return file
    }

    /// Commits reviewed columns and case metadata in one transaction.
    func openCase(_ newCase: LocalCase, files: [LocalEvidence], mappings: [LedgerColumn]) throws {
        try Self.validate(files)
        try verifyOriginals(files.flatMap(\.versions))
        let expected = LedgerColumn.choices(for: files)
        guard !newCase.client.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
              LedgerColumn.complete(mappings), expected.map(\.id) == mappings.map(\.id),
              expected.map(\.columns) == mappings.map(\.columns),
              files.allSatisfy({ $0.role != nil }) else { throw EvidenceFailure("Confirm the ledger columns before opening this case.") }
        var next = index
        next.draft = nil
        next.cases.insert(newCase, at: 0); next.selected = newCase.id.uuidString
        next.files[next.selected] = files.map { original in
            var file = original
            for choice in mappings where choice.fileID == file.id {
                file.read.fields.append(.init(label: choice.target.rawValue, value: choice.columns[choice.index], confirmed: true))
            }
            return file
        }
        try save(next)
        selectedFileID = nil; catalog = .init()
    }

    /// Saves a resumable intake, including actual per-file outcomes and confirmations.
    func saveDraft(_ draft: CaseDraft?) throws {
        var next = index
        next.draft = draft
        try save(next)
    }

    /// Queue originals before extraction; an interrupted process can resume on the next library visit.
    func add(_ additions: [LocalEvidence]) throws {
        try verifyOriginals(additions.flatMap(\.versions))
        var next = index
        let files = additions + localFiles
        try Self.validate(files)
        next.files[next.selected] = files
        try save(next)
    }

    /// Never mutates server releases or held PBC evidence; prior local originals remain available.
    func queueVersion(for id: UUID, from staged: LocalEvidence?) throws {
        var files = localFiles
        guard let i = files.firstIndex(where: { $0.id == id }), !processing.contains("\(scopeKey)/\(id)") else {
            throw EvidenceFailure("This file is being processed.")
        }
        if let staged {
            try verifyOriginals([staged.current])
            files[i].versions.append(staged.current)
            files[i].read = .init()
            files[i].history.append(.init(title: "New version", detail: staged.current.filename))
        } else {
            files[i].read.outcome = .queued
            files[i].read.summary = "Queued for re-extraction"
        }
        try Self.validate(files)
        var next = index
        next.files[next.selected] = files
        try save(next)
    }

    /// Advances each pending file only in its original case and account.
    func finishQueued() async {
        let scope = scopeKey, token = generation
        for file in localFiles where file.read.outcome == .queued {
            guard !Task.isCancelled, scope == scopeKey, token == generation else { return }
            let key = "\(scope)/\(file.id)"
            guard processing.insert(key).inserted else { continue }
            defer { if generation == token { processing.remove(key) } }
            do {
                let result = try await extract(file, verb: file.history.count > 1 ? "Re-extracted" : "Extracted")
                var files = localFiles
                guard let i = files.firstIndex(where: { $0.id == file.id && $0.current.id == file.current.id }) else { continue }
                files[i] = result
                var next = index
                next.files[next.selected] = files
                try save(next)
            } catch is CancellationError { return } catch { message = error.localizedDescription; return }
        }
    }

    /// Replaces the remote catalog after its read-only fetch verifies the current account and origin.
    func refreshCatalog(store: WorkbenchStore, auth: AuthService) async {
        let catalogToken = UUID()
        catalogGeneration = catalogToken
        let scope = scopeKey, token = generation, origin = store.backendURL
        guard !isImported, accountKey != nil, index.selected == store.dataset.rawValue else { catalog = .init(); return }
        let next = await EvidenceCatalog.fetch(store: store, auth: auth)
        guard !Task.isCancelled, generation == token, catalogGeneration == catalogToken, scope == scopeKey, origin == store.backendURL else { return }
        catalog = next
    }
}
