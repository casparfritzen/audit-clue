// NewCaseFlowView.swift
// Four-step, resumable intake. Only readable ledger rows with confirmed source columns open a case.
import SwiftUI

struct NewCaseFlowView: View {
    @Environment(EvidenceWorkspace.self) private var workspace
    @Environment(WorkbenchUIState.self) private var ui
    @Environment(\.dismiss) private var dismiss
    @State private var draft = CaseDraft()
    @State private var loadedAccount: String?
    @State private var request: EvidenceInputKind?
    @State private var choosing: LocalEvidence?
    @State private var error: String?
    @State private var processing: UUID?
    @State private var closing = false
    @State private var restart = 0

    private var finished: Bool { draft.finish != nil }
    private var hasLedger: Bool { draft.files.contains { $0.role == .ledger } }
    private var ready: Bool {
        switch draft.step {
        case 1: !draft.details.client.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        case 2: hasLedger && draft.files.allSatisfy { $0.role != nil }
        case 3: finished
        default: LedgerColumn.complete(draft.mappings)
        }
    }
    private var nextLabel: String { ["Continue","Start extraction","Review results","Open workbench"][draft.step-1] }
    private var title: String {
        ["Start a new case","Add evidence",finished ? "Extraction complete" : "Extracting evidence","Review before you start"][draft.step-1]
    }
    private var subtitle: String {
        switch draft.step {
        case 1: "Name the engagement. You add the ledger, records and documents next."
        case 2: "Add everything you have. We sort it into ledger, records and documents."
        case 3: finished ? "The files below show what could be read on this device." : "Progress is saved on this device. Reopen New case to resume."
        default: "\(draft.details.client) · FY ending \(draft.details.fiscalYearEnd.formatted(date: .abbreviated, time: .omitted)) · \(draft.details.currency)"
        }
    }

    var body: some View {
        VStack(spacing: 0) {
            HStack {
                Button(draft.step == 1 ? "Cancel" : "Back") { back() }.frame(minWidth: 54, minHeight: 44)
                Spacer()
                HStack(spacing: 6) {
                    ForEach(1...4, id: \.self) { step in
                        Capsule().fill(step <= draft.step ? Theme.ink : Theme.cardBorder).frame(width: step == draft.step ? 22 : 6, height: 6)
                    }
                }.accessibilityHidden(true)
                Spacer()
                Text("\(draft.step) of 4").font(Theme.ui(13)).foregroundStyle(Theme.ink3).frame(minWidth: 54)
            }.padding(.horizontal, 12).frame(minHeight: 48)
            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    VStack(alignment: .leading, spacing: 8) {
                        Text(title).font(Theme.title(32)).accessibilityAddTraits(.isHeader)
                        Text(subtitle).font(Theme.ui(15)).foregroundStyle(Theme.ink3)
                    }
                    switch draft.step {
                    case 1: metadata
                    case 2: evidence
                    case 3: extraction
                    default: review
                    }
                }.frame(maxWidth: 640, alignment: .leading).frame(maxWidth: .infinity).padding(20)
            }
            Divider()
            HStack(spacing: 12) {
                Text(note).font(Theme.ui(13)).foregroundStyle(Theme.ink3).frame(maxWidth: .infinity, alignment: .leading)
                Button(nextLabel) { advance() }.buttonStyle(PrimaryButtonStyle()).disabled(!ready)
            }.padding(.horizontal, 20).padding(.vertical, 10).frame(maxWidth: 680)
        }.foregroundStyle(Theme.ink).background(Theme.canvas)
        .interactiveDismissDisabled()
        .onAppear {
            if loadedAccount == nil {
                loadedAccount = workspace.accountKey
                draft = workspace.index.draft ?? CaseDraft()
            }
        }
        .onChange(of: draft) { _, value in
            guard !closing, loadedAccount != nil, workspace.accountKey == loadedAccount else { return }
            do { try workspace.saveDraft(value) } catch { self.error = error.localizedDescription }
        }
        .task(id: "\(draft.step)-\(restart)-\(loadedAccount ?? "")") {
            if draft.step == 3 && !finished && loadedAccount == workspace.accountKey { await run() }
        }
        .modifier(EvidenceInput(request: $request, receive: stage, report: { error = $0 }))
        .sheet(item: $choosing) { file in roleSheet(file) }
        .alert("Evidence import", isPresented: Binding(get: { error != nil }, set: { if !$0 { error = nil } })) {
            Button("OK") { error = nil }
        } message: { Text(error ?? "") }
    }

    private var metadata: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("Client entity").font(Theme.ui(14))
            TextField("e.g. Kestrel Logistics GmbH", text: $draft.details.client).textContentType(.organizationName)
                .textFieldStyle(.plain).padding(.horizontal, 14).frame(minHeight: 50).evidenceCard()
                .accessibilityLabel("Client entity")
            VStack(spacing: 0) {
                DatePicker("Fiscal year end", selection: $draft.details.fiscalYearEnd, displayedComponents: .date).padding(12)
                Divider()
                Picker("Reporting currency", selection: $draft.details.currency) {
                    ForEach(["EUR","USD","GBP","CHF","CAD","AUD","JPY"], id: \.self) { Text($0).tag($0) }
                }.pickerStyle(.menu).frame(maxWidth: .infinity, alignment: .trailing).overlay(alignment: .leading) { Text("Reporting currency") }.padding(12)
            }.evidenceCard().padding(.vertical, 8)
            Text("Engagement reference · optional").font(Theme.ui(14))
            TextField("ENG-2026-0142", text: $draft.details.reference).font(Theme.mono(15))
                .autocorrectionDisabled().textFieldStyle(.plain).padding(.horizontal, 14).frame(minHeight: 50).evidenceCard()
        }
    }

    private var evidence: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(spacing: 10) {
                ForEach(EvidenceInputKind.allCases) { source in
                    Button { request = source } label: {
                        VStack(spacing: 9) { Image(systemName: source.symbol).font(.title2); Text(source.title).font(Theme.ui(15, weight: .medium)) }
                        .frame(maxWidth: .infinity, minHeight: 92).evidenceCard()
                    }.buttonStyle(.plain)
                }
            }
            ScrollView(.horizontal) {
                HStack {
                    EvidencePill(text: hasLedger ? "General ledger" : "General ledger · required", color: hasLedger ? Theme.ok : Theme.roseInk)
                    EvidencePill(text: "\(draft.files.filter { $0.role?.isRecord == true }.count) record tables", color: Theme.ink3)
                    EvidencePill(text: "\(draft.files.filter { $0.role == .document }.count) documents", color: Theme.ink3)
                }
            }.scrollIndicators(.hidden)
            if draft.files.isEmpty {
                VStack(spacing: 6) {
                    Text("Nothing added yet").font(Theme.ui(16, weight: .medium))
                    Text("Start with the general ledger from Files.").font(Theme.ui(14)).foregroundStyle(Theme.ink3)
                }.frame(maxWidth: .infinity).padding(.vertical, 30)
                .overlay(RoundedRectangle(cornerRadius: 16).strokeBorder(Theme.cardBorder, style: StrokeStyle(lineWidth: 1.5, dash: [5,4])))
            } else {
                VStack(spacing: 0) {
                    ForEach(draft.files.filter { $0.role == nil } + draft.files.filter { $0.role != nil }) { file in
                        HStack(spacing: 10) {
                            EvidenceFileIcon(name: file.current.filename)
                            Button { choosing = file } label: {
                                VStack(alignment: .leading, spacing: 3) {
                                    Text(file.current.filename).font(Theme.ui(15, weight: .medium)).lineLimit(1)
                                    Text("\(file.current.bytes.formatted(.byteCount(style: .file))) · \(file.role?.rawValue ?? "Type not recognised")")
                                        .font(Theme.ui(13)).foregroundStyle(file.role == nil ? Theme.roseInk : Theme.ink3)
                                }.frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
                            }.buttonStyle(.plain)
                            if file.role == nil {
                                Button { choosing = file } label: { EvidencePill(text: "Choose type", color: Theme.roseInk).frame(minHeight: 44) }
                                    .accessibilityLabel("Choose type for \(file.current.filename)")
                            }
                            Button { remove(file) } label: { Image(systemName: "xmark").frame(width: 44, height: 44) }
                                .accessibilityLabel("Remove \(file.current.filename)")
                        }.padding(.leading, 12).frame(minHeight: 60)
                        Divider()
                    }
                }.evidenceCard()
            }
        }
    }

    private var extraction: some View {
        let count = draft.files.count
        let done = draft.files.filter { $0.read.outcome != .queued }.count
        let failures = draft.files.filter { $0.read.outcome == .failed }.count
        return VStack(spacing: 16) {
            LazyVGrid(columns: [.init(.flexible()),.init(.flexible())], spacing: 10) {
                stageCard("Read", "doc", "\(count)/\(count)", "Originals saved", progress: 1)
                stageCard("Extract", "text.viewfinder", "\(done)/\(count)", failures == 0 ? "On-device parsers" : "\(failures) couldn’t be read", progress: fraction(done,count))
                stageCard("Index", "list.bullet", "\(done)/\(count)", "Outcomes recorded", progress: fraction(done,count))
                stageCard("Schemes", "square.stack", "—", "Mining unavailable", progress: nil)
            }
            VStack(spacing: 0) {
                ForEach(draft.files) { file in
                    HStack {
                        VStack(alignment: .leading, spacing: 3) {
                            Text(file.current.filename).font(Theme.ui(15, weight: .medium)).lineLimit(1)
                            Text(processing == file.id ? "Extracting…" : file.read.summary).font(Theme.ui(13)).foregroundStyle(Theme.ink3)
                        }
                        Spacer()
                        if processing == file.id { ProgressView() } else { EvidenceStatusIcon(outcome: file.read.outcome) }
                    }.padding(12)
                    Divider()
                }
            }.evidenceCard()
        }
    }

    private var review: some View {
        let records = draft.files.filter { $0.role?.isRecord == true && !$0.read.columns.isEmpty }
        let docs = draft.files.filter { $0.role == .document }
        return VStack(alignment: .leading, spacing: 12) {
            LazyVGrid(columns: [.init(.flexible()),.init(.flexible())], spacing: 10) {
                stat("Ledger entries", draft.files.filter { $0.role == .ledger }.reduce(0) { $0 + $1.read.rows }.formatted())
                stat("Records", String(records.count))
                stat("Documents read", "\(docs.filter { [.extracted,.recognized,.partial].contains($0.read.outcome) }.count) of \(docs.count)")
                stat("Schemes found", "—")
            }
            Text("Needs your attention").font(Theme.ui(14, weight: .medium)).foregroundStyle(Theme.ink3)
            VStack(alignment: .leading, spacing: 12) {
                Text(mappingHeading)
                    .font(Theme.ui(15, weight: .medium))
                ForEach($draft.mappings) { $choice in
                    VStack(alignment: .leading, spacing: 2) {
                        Text("\(choice.filename) · \(choice.target.rawValue)").font(Theme.ui(13)).foregroundStyle(Theme.ink3)
                        HStack {
                            Picker(choice.target.rawValue, selection: Binding(get: { choice.index }, set: { choice.index = $0; choice.confirmed = false })) {
                                Text("Choose column").tag(-1)
                                ForEach(choice.columns.indices, id: \.self) { i in if !choice.columns[i].isEmpty { Text(choice.columns[i]).tag(i) } }
                            }.pickerStyle(.menu).accessibilityLabel("Source column for \(choice.target.rawValue)")
                            Spacer()
                            Button(choice.confirmed ? "Confirmed" : "Confirm") { choice.confirmed.toggle() }
                                .foregroundStyle(choice.confirmed ? Theme.ok : Theme.ink).disabled(choice.index < 0).frame(minHeight: 44)
                                .accessibilityLabel("\(choice.confirmed ? "Confirmed" : "Confirm") \(choice.target.rawValue)")
                        }
                    }
                }
                if !draft.mappings.isEmpty && draft.mappings.allSatisfy(\.confirmed) && !LedgerColumn.complete(draft.mappings) {
                    Text("Choose a different source column for each required field.").foregroundStyle(Theme.bad)
                }
                ForEach(draft.files.filter { [.failed,.recognized,.partial,.empty].contains($0.read.outcome) }) { file in
                    Divider()
                    HStack { EvidenceStatusIcon(outcome: file.read.outcome); Text("\(file.current.filename) · \(file.read.summary)").font(Theme.ui(14)) }
                }
            }.padding(14).frame(maxWidth: .infinity, alignment: .leading).evidenceCard()
            Text("Schemes found").font(Theme.ui(14, weight: .medium)).foregroundStyle(Theme.ink3)
            Text("Scheme mining is unavailable for imported cases. Open the workbench to inspect this case’s evidence.")
                .font(Theme.ui(15)).frame(maxWidth: .infinity, alignment: .leading).padding(14).evidenceCard()
        }
    }

    /// Tracks remaining operator confirmations and distinguishes duplicate source assignments.
    private var mappingHeading: String {
        let choices = draft.mappings
        guard !choices.isEmpty else { return "Add a readable ledger with data rows." }
        if LedgerColumn.complete(choices) { return "Ledger columns confirmed" }
        let remaining = choices.filter { !$0.confirmed }.count
        if remaining == 0 { return "Review the ledger columns" }
        return remaining == 1 ? "Confirm 1 ledger column" : "Confirm \(remaining) ledger columns"
    }

    private var note: String {
        switch draft.step {
        case 1: return "Client entity is required."
        case 2: return !hasLedger ? "Add a general ledger to continue." : ready ? "\(draft.files.count) files ready" : "Choose a type for each file."
        case 3: if let start = draft.start, let finish = draft.finish { return String(format: "Done in %.1fs.", max(0,finish.timeIntervalSince(start))) }; return "Progress saves after each file."
        default: return ready ? "Ready to open." : "Confirm the source columns."
        }
    }

    /// Creates the type selector with all supported corporate record roles.
    private func roleSheet(_ file: LocalEvidence) -> some View {
        NavigationStack {
            List(EvidenceRole.allCases) { role in
                Button {
                    if let i = draft.files.firstIndex(where: { $0.id == file.id }) { draft.files[i].role = role }
                    choosing = nil
                } label: {
                    HStack { Text(role.rawValue); Spacer(); if file.role == role { Image(systemName: "checkmark") } }
                }
            }.navigationTitle("What is this file?").navigationBarTitleDisplayMode(.inline)
        }.presentationDragIndicator(.visible)
    }

    /// Saves staged originals as one atomic draft update, cleaning up a rejected batch.
    private func stage(_ urls: [URL]) {
        guard workspace.accountKey == loadedAccount else { return }
        var additions: [LocalEvidence] = []
        let batch = draft.files.first?.batch ?? UUID()
        do {
            for url in urls {
                additions.append(try workspace.stage(url, batch: batch, label: "Initial bundle"))
                try EvidenceWorkspace.validate(draft.files + additions)
            }
            var next = draft; next.files += additions
            try workspace.saveDraft(next); draft = next
        } catch { workspace.discard(additions); self.error = error.localizedDescription }
    }

    /// Removes draft metadata before discarding its original.
    private func remove(_ file: LocalEvidence) {
        do {
            var next = draft
            next.files.removeAll { $0.id == file.id }
            try workspace.saveDraft(next); draft = next; workspace.discard([file])
        } catch { self.error = error.localizedDescription }
    }

    /// Returns to evidence selection from review, or discards the draft when cancelling at step one.
    private func back() {
        if draft.step == 1 {
            do { try workspace.saveDraft(nil); closing = true; workspace.discard(draft.files); dismiss() } catch { self.error = error.localizedDescription }
        } else {
            draft.step = draft.step == 4 ? 2 : draft.step - 1
            processing = nil
        }
    }

    /// Starts the next intake step or commits the reviewed case and opens its workbench.
    private func advance() {
        guard ready, loadedAccount == workspace.accountKey else { return }
        if draft.step == 4 {
            do {
                var details = draft.details; details.client = details.client.trimmingCharacters(in: .whitespacesAndNewlines)
                try workspace.openCase(details, files: draft.files, mappings: draft.mappings)
                closing = true; ui.compactColumn = .sidebar; ui.workbenchTab = .schemes; dismiss()
            } catch { self.error = error.localizedDescription }
        } else {
            if draft.step == 2 { draft.start = Date(); draft.finish = nil; draft.mappings = [] }
            draft.step += 1
        }
    }

    /// Resumes queued files after foregrounding or a relaunch, checkpointing each completed read.
    private func run() async {
        for file in draft.files where file.read.outcome == .queued {
            guard !Task.isCancelled, draft.step == 3, loadedAccount == workspace.accountKey else { return }
            processing = file.id
            do {
                let output = try await workspace.extract(file, verb: "Extracted")
                guard draft.step == 3, let i = draft.files.firstIndex(where: { $0.id == file.id }) else { return }
                draft.files[i] = output; try workspace.saveDraft(draft)
            } catch is CancellationError { return }
            catch { processing = nil; self.error = error.localizedDescription; return }
        }
        guard !Task.isCancelled, draft.step == 3 else { return }
        processing = nil; draft.finish = Date(); draft.mappings = LedgerColumn.choices(for: draft.files)
    }

    /// Displays one measured review value beneath its label.
    private func stat(_ name: String, _ value: String) -> some View {
        VStack(alignment: .leading, spacing: 4) { Text(name).font(Theme.ui(13)).foregroundStyle(Theme.ink3); Text(value).font(Theme.mono(22)) }
            .frame(maxWidth: .infinity, alignment: .leading).padding(14).evidenceCard()
    }
    /// Calculates per-file progress with a nonzero denominator for an empty queue.
    private func fraction(_ n: Int, _ d: Int) -> Double { Double(n) / Double(max(1,d)) }
    /// Displays a processing stage with its count, progress bar and current outcome.
    private func stageCard(_ name: String, _ icon: String, _ count: String, _ detail: String, progress: Double?) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 5) { Image(systemName: icon); Text(name); Spacer(minLength: 0); Text(count).font(Theme.mono(12)) }.font(Theme.ui(14))
            ProgressView(value: progress ?? 0).tint(Theme.ok)
            Text(detail).font(Theme.ui(12)).foregroundStyle(Theme.ink3)
        }.padding(12).evidenceCard()
    }
}
