// EvidenceDetailView.swift
// Displays provenance, source, verified citations and immutable local versions for a selected file.
import SwiftUI

struct EvidenceDetailView: View {
    @Environment(EvidenceWorkspace.self) private var workspace
    @Environment(WorkbenchStore.self) private var store
    @Environment(WorkbenchUIState.self) private var ui

    var body: some View {
        let file = (workspace.localFiles.map(CatalogFile.local) + workspace.catalog.remote).first { $0.id == workspace.selectedFileID }
        Group {
            if let file { EvidenceInspector(file: file).id("\(workspace.scopeKey):\(store.backendURL):\(file.id)") }
            else {
                VStack(alignment: .leading, spacing: 0) {
                    if ui.isCompact {
                        Button {
                            workspace.selectedFileID = nil
                            ui.compactColumn = .sidebar
                        } label: {
                            Label("Evidence", systemImage: "chevron.left").frame(minHeight: 44)
                        }.padding(.horizontal, 16).accessibilityLabel("Back to Evidence")
                    }
                    ContentUnavailableView("Select an evidence file", systemImage: "doc.text.magnifyingglass",
                                           description: Text("Its extracted fields, source and history appear here."))
                }
            }
        }.frame(maxWidth: .infinity, maxHeight: .infinity).background(Theme.canvas)
            .toolbar(.hidden, for: .navigationBar)
    }
}

private struct EvidenceInspector: View {
    @Environment(EvidenceWorkspace.self) private var workspace
    @Environment(WorkbenchStore.self) private var store
    @Environment(WorkbenchUIState.self) private var ui
    @Environment(AuthService.self) private var auth
    let file: CatalogFile
    @State private var segment = 0
    @State private var remote: DocViewResponse?
    @State private var sourceError: String?
    @State private var attempt = 0
    @State private var input: EvidenceInputKind?
    @State private var error: String?
    private struct Field {
        let label, value: String
        var tag: String?
        var tint: Color = Theme.roseInk
    }
    private var statusColor: Color {
        switch file {
        case .local(let f):
            switch f.read.outcome { case .failed: Theme.bad; case .recognized, .partial: Theme.warn; case .extracted: Theme.ok; default: Theme.ink3 }
        case .held(let f): f.modelRead ? Theme.warn : Theme.ok
        case .released: Theme.ink2
        }
    }
    private var metadata: String {
        switch file {
        case .local(let f): "\(f.role?.rawValue ?? f.current.ext.uppercased()) · \(f.current.bytes.formatted(.byteCount(style: .file))) · \(f.batchName)"
        case .released(let f): "\(f.format.uppercased()) · \(f.bytes.formatted(.byteCount(style: .file))) · Final release"
        case .held(let f): "\(f.meta.contentType) · \(f.meta.entryNumber)"
        }
    }

    var body: some View {
        VStack(spacing: 0) {
            HStack {
                if ui.isCompact {
                    Button { ui.compactColumn = .sidebar } label: { Label("Evidence", systemImage: "chevron.left").frame(minHeight: 44) }
                }
                Spacer(); EvidencePill(text: file.status, color: statusColor)
            }.frame(minHeight: 48).padding(.horizontal, 16)
            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    HStack(alignment: .top, spacing: 12) {
                        EvidenceFileIcon(name: file.filename, large: true)
                        VStack(alignment: .leading, spacing: 4) {
                            Text(file.filename).font(Theme.ui(17, weight: .semibold)).textSelection(.enabled)
                            Text(metadata).font(Theme.ui(13)).foregroundStyle(Theme.ink3)
                        }
                    }
                    if file.needsLook {
                        switch file {
                        case .local(let f): Banner(tone: f.read.outcome == .failed ? .bad : .warn, title: f.read.summary,
                                                   detail: f.read.outcome == .recognized ? "Check the recognized text against the original." : nil)
                        case .held: Banner(tone: .warn, title: "Read by model", detail: "Compare the reading with the source image before citing it.")
                        default: EmptyView()
                        }
                    }
                    Picker("File view", selection: $segment) { Text("Extracted").tag(0); Text("Source").tag(1) }.pickerStyle(.segmented)
                    if let sourceError {
                        Banner(tone: .warn, title: "Source unavailable", detail: sourceError, actionLabel: "Retry", action: { attempt += 1 })
                    }
                    if segment == 0 { fieldTable; uses; history }
                    else { source }
                }.padding(16).frame(maxWidth: 820, alignment: .leading).frame(maxWidth: .infinity)
            }
            if case .local(let f) = file {
                Divider()
                HStack(spacing: 10) {
                    Button { queue(f, replacing: nil) } label: {
                        Label("Re-extract", systemImage: "arrow.clockwise").frame(maxWidth: .infinity)
                    }.buttonStyle(SecondaryButtonStyle())
                    Button { input = .files } label: { Label("New version", systemImage: "plus").frame(maxWidth: .infinity) }
                        .buttonStyle(SecondaryButtonStyle())
                }.disabled(f.read.outcome == .queued).padding(.horizontal, 16).padding(.vertical, 8).background(Theme.paper)
            }
        }.foregroundStyle(Theme.ink)
        .task(id: attempt) { await load() }
        .modifier(EvidenceInput(request: $input, multiple: false, receive: { urls in
            if case .local(let f) = file, let url = urls.first { queue(f, replacing: url) }
        }, report: { error = $0 }))
        .alert("Evidence file", isPresented: Binding(get: { error != nil }, set: { if !$0 { error = nil } })) {
            Button("OK") { error = nil }
        } message: { Text(error ?? "") }
    }

    private var fields: [Field] {
        if case .local(let f) = file {
            return f.read.fields.map { field in
                let tag = field.confirmed ? "Confirmed" : field.confidence.map { "\(Int(($0 * 100).rounded()))%" }
                return Field(label: field.label, value: field.value, tag: tag, tint: field.confirmed ? Theme.ok : (field.confidence ?? 1) < 0.8 ? Theme.warn : Theme.ink3)
            }
        }
        var results: [Field] = []
        if case .table(let t) = remote?.view { results += t.meta.map { .init(label: $0.key, value: $0.value) } }
        switch file {
        case .held(let f):
            results += f.quotes.filter { $0.verified == .textMatch || $0.verified == .modelReadImage }.map {
                Field(label: "Quote", value: $0.text, tag: $0.verified == .textMatch ? "Quoted" : "Read by model",
                      tint: $0.verified == .textMatch ? Theme.roseInk : Theme.warn)
            }
        case .released(let f):
            if case .table(let t) = remote?.view {
                results += t.columns.enumerated().map { Field(label: "Column \($0.offset + 1)", value: $0.element) }
            } else if case .image(let image) = remote?.view { results.append(.init(label: "Pages", value: String(image.pages.count))) }
            else { results.append(.init(label: "Title", value: f.title)) }
        default: break
        }
        return results
    }

    private var fieldTable: some View {
        VStack(alignment: .leading, spacing: 0) {
            if fields.isEmpty {
                if waiting { ProgressView("Loading source…").padding(16) }
                else { Text("No extracted fields available.").font(Theme.ui(14)).foregroundStyle(Theme.ink3).padding(16) }
            } else {
                ForEach(Array(fields.enumerated()), id: \.offset) { i, field in
                    if i != 0 { Divider() }
                    HStack(alignment: .firstTextBaseline, spacing: 12) {
                        Text(field.label).font(Theme.ui(14)).foregroundStyle(Theme.ink3).frame(width: 96,alignment: .leading)
                        VStack(alignment: .leading, spacing: 4) {
                            Text(field.value).font(Theme.ui(15)).textSelection(.enabled)
                            if let tag = field.tag { EvidencePill(text: tag, color: field.tint) }
                        }.frame(maxWidth: .infinity, alignment: .leading)
                    }.padding(.horizontal, 12).padding(.vertical, 10).frame(minHeight: 48)
                }
            }
        }.frame(maxWidth: .infinity, alignment: .leading).evidenceCard()
    }
    private var waiting: Bool { if case .local = file { false } else { remote == nil && sourceError == nil } }

    @ViewBuilder private var uses: some View {
        if case .held(let f) = file, !f.uses.isEmpty {
            Text("Used in").font(Theme.ui(14, weight: .medium)).foregroundStyle(Theme.ink3)
            VStack {
                ForEach(f.uses) { use in
                    Button {
                        store.selectLead(use.id); ui.workbenchTab = .schemes; ui.compactColumn = .detail
                    } label: {
                        HStack { Text(use.title).multilineTextAlignment(.leading); Spacer(); Image(systemName: "chevron.right") }
                            .frame(minHeight: 52).padding(.horizontal, 12)
                    }.buttonStyle(.plain)
                }
            }.evidenceCard()
        }
    }

    private var history: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("History").font(Theme.ui(14, weight: .medium)).foregroundStyle(Theme.ink3)
            switch file {
            case .local(let f):
                ForEach(f.history) { event in
                    historyRow(event.title, "\(event.date.formatted(date: .abbreviated, time: .shortened)) · \(event.detail)")
                }
                if let digest = f.read.digest { Text("SHA-256  \(digest)").font(Theme.mono(11)).foregroundStyle(Theme.ink3).textSelection(.enabled) }
            case .held(let f):
                historyRow("Received from a PBC request", f.meta.entryNumber)
                if let reading = f.reading { historyRow("Read", "\(reading.readAt) · \(reading.model)") }
            case .released(let f): historyRow("Released with the Final dataset", f.path)
            }
        }
    }

    /// Displays the action and provenance for one file-history event.
    private func historyRow(_ title: String, _ detail: String) -> some View {
        HStack(alignment: .top, spacing: 12) {
            Circle().fill(Theme.mute).frame(width: 8,height: 8).padding(.top, 5)
            VStack(alignment: .leading, spacing: 4) { Text(title).font(Theme.ui(15)); Text(detail).font(Theme.ui(13)).foregroundStyle(Theme.ink3) }
        }
    }

    @ViewBuilder private var source: some View {
        if case .local(let f) = file { LocalEvidenceSource(file: f) }
        else if let remote {
            RemoteEvidenceSource(response: remote, file: file, highlights: fields.filter { $0.tag == "Quoted" }.map(\.value))
        } else if waiting { ProgressView("Loading source…") }
    }

    /// Requests only an immutable published source or an already-held document view.
    private func load() async {
        sourceError = nil
        do {
            let result: DocViewResponse
            switch file {
            case .local: return
            case .held(let f):
                result = try await store.client.documentView(store.dataset, documentId: f.meta.documentId)
                guard result.documentId == f.meta.documentId else { throw EvidenceFailure("Source identifier mismatch.") }
            case .released(let f): result = try await ReleaseGateway.source(f.id, auth: auth)
            }
            if !Task.isCancelled { remote = result }
        } catch { if !Task.isCancelled { sourceError = error.localizedDescription } }
    }

    /// Saves a re-extraction or replacement and preserves the previous source and audit history.
    private func queue(_ f: LocalEvidence, replacing url: URL?) {
        var staged: LocalEvidence?
        do {
            if let url { staged = try workspace.stage(url, batch: f.batch, label: f.batchName) }
            try workspace.queueVersion(for: f.id, from: staged)
            Task { await workspace.finishQueued() }
        } catch {
            if let staged { workspace.discard([staged]) }
            self.error = error.localizedDescription
        }
    }
}
