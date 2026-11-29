// EvidenceLibraryView.swift
// The Evidence tab lists actual files and import batches. The case picker switches the library and workbench together.
import SwiftUI

extension View {
    /// Shared raised surface used by the handoff's rows, source tiles and summary cards.
    func evidenceCard() -> some View {
        background(Theme.paper, in: RoundedRectangle(cornerRadius: 14))
            .overlay(RoundedRectangle(cornerRadius: 14).strokeBorder(Theme.cardBorder))
    }
}
struct EvidencePill: View {
    let text: String
    let color: Color
    var body: some View {
        Text(text).font(Theme.ui(13, weight: .medium)).foregroundStyle(color).padding(.horizontal, 10).padding(.vertical, 6)
            .background(color.opacity(0.11), in: Capsule())
    }
}
struct EvidenceFileIcon: View {
    let name: String
    var large = false
    var body: some View {
        let ext = (name as NSString).pathExtension.lowercased()
        let symbol = ["csv","tsv","xlsx","gz"].contains(ext) ? "tablecells" : ext == "eml" ? "envelope" :
            ["jpg","jpeg","png","heic","heif","tif","tiff"].contains(ext) ? "photo" : "doc.text"
        Image(systemName: symbol).font(.system(size: large ? 24 : 16)).foregroundStyle(Theme.ink2)
            .frame(width: large ? 50 : 36, height: large ? 50 : 36)
            .background(Theme.selected, in: RoundedRectangle(cornerRadius: large ? 14 : 9)).accessibilityHidden(true)
    }
}
struct EvidenceStatusIcon: View {
    let outcome: FileOutcome
    var body: some View {
        switch outcome {
        case .queued: Image(systemName: "clock").foregroundStyle(Theme.ink3)
        case .extracted: Image(systemName: "checkmark.circle.fill").foregroundStyle(Theme.ok)
        case .partial: Image(systemName: "exclamationmark.triangle").foregroundStyle(Theme.warn)
        case .recognized: Image(systemName: "text.viewfinder").foregroundStyle(Theme.warn)
        case .empty: Image(systemName: "minus.circle").foregroundStyle(Theme.ink3)
        case .failed: Image(systemName: "exclamationmark.circle").foregroundStyle(Theme.bad)
        }
    }
}

struct CasePickerView: View {
    @Environment(EvidenceWorkspace.self) private var workspace
    @Environment(WorkbenchStore.self) private var store
    @Environment(\.dismiss) private var dismiss
    let onNewCase: () -> Void
    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            HStack { Text("Cases").font(Theme.title(30)); Spacer(); Button("Done") { dismiss() }.frame(minHeight: 44) }
            ScrollView {
                VStack(spacing: 0) {
                    ForEach(workspace.index.cases) { item in
                        choice(item.client, "New case · \(workspace.index.files[item.id.uuidString]?.count ?? 0) files", active: workspace.index.selected == item.id.uuidString) {
                            do { try workspace.selectImported(item.id); dismiss() } catch { workspace.message = error.localizedDescription }
                        }
                    }
                    ForEach(DatasetKey.allCases) { dataset in
                        choice(dataset.company, datasetSubtitle(dataset),
                               active: workspace.index.selected == dataset.rawValue) {
                            workspace.selectDataset(dataset, store: store)
                            if workspace.index.selected == dataset.rawValue { dismiss() }
                        }
                    }
                }.evidenceCard()
            }.frame(maxHeight: 340)
            Button { dismiss(); onNewCase() } label: {
                Label(workspace.index.draft == nil ? "New case" : "Resume new case", systemImage: "plus").frame(maxWidth: .infinity)
            }.buttonStyle(PrimaryButtonStyle())
        }.padding(20).frame(maxWidth: 540).foregroundStyle(Theme.ink).presentationDragIndicator(.visible)
    }

    /// Includes only an entry count actually supplied by the selected dataset’s overview.
    private func datasetSubtitle(_ dataset: DatasetKey) -> String {
        var parts = [dataset == .practice ? "Practice dataset" : "Final dataset"]
        if let overview = store.overview.value, overview.dataset == dataset.rawValue {
            parts.append("\(overview.uniqueEntries.formatted()) entries")
        }
        if dataset == .final { parts.append("PBC locked") }
        return parts.joined(separator: " · ")
    }

    /// Displays a case and marks the active selection.
    private func choice(_ title: String, _ detail: String, active: Bool, select: @escaping () -> Void) -> some View {
        Button(action: select) {
            HStack(spacing: 12) {
                Text(String(title.prefix(1)).uppercased()).font(Theme.ui(16, weight: .semibold)).frame(width: 36,height: 36)
                    .background(Theme.selected, in: RoundedRectangle(cornerRadius: 9))
                VStack(alignment: .leading, spacing: 3) { Text(title).font(Theme.ui(16, weight: .medium)); Text(detail).font(Theme.ui(13)).foregroundStyle(Theme.ink3) }
                Spacer()
                if active { Image(systemName: "checkmark").foregroundStyle(Theme.roseInk) }
            }.frame(minHeight: 56).padding(.horizontal, 12).contentShape(.rect)
        }.buttonStyle(.plain)
    }
}

struct EvidenceLibraryView: View {
    @Environment(EvidenceWorkspace.self) private var workspace
    @Environment(WorkbenchStore.self) private var store
    @Environment(WorkbenchUIState.self) private var ui
    @Environment(AuthService.self) private var auth
    @State private var filterKey = "all"
    @State private var addSheet = false
    @State private var requested: EvidenceInputKind?
    @State private var input: EvidenceInputKind?
    @State private var attempt = 0
    @State private var loading = false
    @State private var receipt: String?
    private var files: [CatalogFile] { workspace.localFiles.map(CatalogFile.local) + workspace.catalog.remote }
    private var filtered: [CatalogFile] {
        files.filter { file in filterKey == "all" || (filterKey == "look" && file.needsLook) || file.batch == filterKey }
    }
    private var batches: [(id: String, title: String)] {
        var seen = Set<String>()
        return files.compactMap { seen.insert($0.batch).inserted ? ($0.batch, $0.batchName) : nil }
    }
    private var catalogKey: String {
        let leads = store.leads.value
        let held = ((leads?.leads ?? []) + (leads?.lookalikes ?? [])).filter { $0.heldEntryCount > 0 }.map { "\($0.id):\($0.heldEntryCount)" }
        return [workspace.scopeKey, store.backendURL, store.dataset.rawValue, String(leads != nil), held.joined(separator: "|"),
                store.lead?.id ?? "", store.lead?.reading?.readAt ?? "", String(attempt)].joined(separator: "#")
    }

    var body: some View {
        @Bindable var workspace = workspace
        ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                HStack {
                    VStack(alignment: .leading, spacing: 4) {
                        Text("Evidence").font(Theme.title(34)).accessibilityAddTraits(.isHeader)
                        Text("\(files.count) \(files.count == 1 ? "file" : "files") · \(batches.count) \(batches.count == 1 ? "import" : "imports")")
                            .font(Theme.ui(13)).foregroundStyle(Theme.ink3)
                    }
                    Spacer()
                    Button { addSheet = true } label: {
                        Image(systemName: "plus").font(.system(size: 20, weight: .medium)).frame(width: 44,height: 44)
                            .background(Theme.ink, in: Circle()).foregroundStyle(Theme.onInk)
                    }.accessibilityLabel("Add evidence").disabled(workspace.loadFailure != nil)
                }
                if let receipt { Label(receipt, systemImage: "checkmark.circle").font(Theme.ui(13)).foregroundStyle(Theme.ok) }
                ScrollView(.horizontal) {
                    HStack(spacing: 7) {
                        chip("All \(files.count)", key: "all")
                        chip("Needs a look \(files.filter(\.needsLook).count)", key: "look")
                        ForEach(batches, id: \.id) { batch in chip(batch.title, key: batch.id) }
                    }
                }.scrollIndicators(.hidden)
                if let warning = workspace.loadFailure ?? workspace.catalog.warning {
                    Banner(tone: .warn, title: "Library partially available", detail: warning,
                           actionLabel: workspace.loadFailure == nil ? "Retry catalog" : nil, action: { attempt += 1 })
                }
                if filtered.isEmpty {
                    if loading && !workspace.isImported {
                        HStack { ProgressView(); Text("Loading evidence…") }.font(Theme.ui(14)).padding(.vertical, 18)
                    } else {
                        VStack(alignment: .leading, spacing: 6) {
                            Text(filterKey == "all" ? "No evidence files yet" : "No files in this filter").font(Theme.ui(16, weight: .medium))
                            Text(filterKey == "all" ? "Add a file, a photo or a document scan." : "Choose All to see this case’s files.")
                                .font(Theme.ui(14)).foregroundStyle(Theme.ink3)
                        }.padding(16).frame(maxWidth: .infinity, alignment: .leading).evidenceCard()
                    }
                } else {
                    LazyVStack(spacing: 0) {
                        ForEach(filtered) { file in
                            Button {
                                workspace.selectedFileID = file.id; ui.compactColumn = .detail
                            } label: {
                                HStack(spacing: 10) {
                                    EvidenceFileIcon(name: file.filename)
                                    VStack(alignment: .leading, spacing: 3) {
                                        Text(file.filename).font(Theme.ui(15, weight: .medium)).lineLimit(1)
                                        Text(file.summary).font(Theme.ui(13)).foregroundStyle(Theme.ink3).lineLimit(2)
                                    }
                                    Spacer(minLength: 0)
                                    switch file {
                                    case .local(let f):
                                        if f.read.outcome == .queued { ProgressView().controlSize(.small) }
                                        else { EvidenceStatusIcon(outcome: f.read.outcome) }
                                    case .held(let f): Image(systemName: f.modelRead ? "text.viewfinder" : "doc.badge.clock").foregroundStyle(f.modelRead ? Theme.warn : Theme.ink3)
                                    case .released: Image(systemName: "tray.full").foregroundStyle(Theme.ink3)
                                    }
                                    Image(systemName: "chevron.right").font(.caption).foregroundStyle(Theme.ink3)
                                }.frame(minHeight: 58).padding(.horizontal, 12)
                                    .background(workspace.selectedFileID == file.id && !ui.isCompact ? Theme.selected : Color.clear)
                                    .contentShape(.rect)
                            }.buttonStyle(.plain).accessibilityLabel("\(file.filename), \(file.status), \(file.summary)")
                            Divider()
                        }
                    }.evidenceCard()
                }
            }.padding(16)
        }.background(Theme.canvas).foregroundStyle(Theme.ink)
        .onChange(of: workspace.scopeKey) { filterKey = "all"; receipt = nil }
        .task(id: catalogKey) {
            loading = true
            await workspace.refreshCatalog(store: store, auth: auth)
            if !Task.isCancelled { loading = false }
        }
        .task(id: workspace.scopeKey) { await workspace.finishQueued() }
        .task(id: receipt) { guard receipt != nil else { return }; try? await Task.sleep(for: .seconds(3.6)); if !Task.isCancelled { receipt = nil } }
        .sheet(isPresented: $addSheet, onDismiss: { input = requested; requested = nil }) { addPanel }
        .modifier(EvidenceInput(request: $input, receive: addFiles, report: { workspace.message = $0 }))
        .alert("Evidence library", isPresented: Binding(get: { workspace.message != nil }, set: { if !$0 { workspace.message = nil } })) {
            Button("OK") { workspace.message = nil }
        } message: { Text(workspace.message ?? "") }
    }

    /// Filters the library to the chosen status or import batch.
    private func chip(_ text: String, key: String) -> some View {
        let active = key == filterKey
        return Button { filterKey = key } label: {
            Text(text).font(Theme.ui(13, weight: .medium)).foregroundStyle(active ? Theme.onInk : Theme.ink2)
                .padding(.horizontal, 12).frame(minHeight: 31).background(active ? Theme.ink : Theme.selected, in: Capsule()).frame(minHeight: 44)
        }.buttonStyle(.plain).accessibilityAddTraits(active ? .isSelected : [])
    }

    private var addPanel: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("Add evidence").font(Theme.title(28))
            ForEach(EvidenceInputKind.allCases) { source in
                Button { requested = source; addSheet = false } label: {
                    HStack(spacing: 12) {
                        Image(systemName: source.symbol).frame(width: 34,height: 34).background(Theme.selected,in: RoundedRectangle(cornerRadius: 9))
                        VStack(alignment: .leading, spacing: 3) {
                            Text(source.fullTitle).font(Theme.ui(16, weight: .medium))
                            Text(source.help).font(Theme.ui(14)).foregroundStyle(Theme.ink3)
                        }; Spacer(); Image(systemName: "chevron.right").foregroundStyle(Theme.ink3)
                    }.frame(minHeight: 52)
                }.buttonStyle(.plain)
            }
        }.padding(20).frame(maxWidth: 540).presentationDetents([.height(305), .medium]).presentationDragIndicator(.visible)
    }

    /// Shows each pending addition immediately; extraction writes the device's actual parser result.
    private func addFiles(_ urls: [URL]) {
        var additions: [LocalEvidence] = []
        let batch = UUID(), scope = workspace.scopeKey
        do {
            for url in urls {
                additions.append(try workspace.stage(url, batch: batch, label: "Manual upload"))
                try EvidenceWorkspace.validate(workspace.localFiles + additions)
            }
            guard !additions.isEmpty else { return }
            try workspace.add(additions); filterKey = "all"
            Task {
                await workspace.finishQueued()
                guard scope == workspace.scopeKey else { return }
                let ids = Set(additions.map(\.id))
                let results = workspace.localFiles.filter { ids.contains($0.id) }
                if results.allSatisfy({ $0.read.outcome != .queued }) {
                    let failures = results.filter { $0.read.outcome == .failed }.count
                    receipt = "\(results.count) files added" + (failures > 0 ? " · \(failures) couldn’t be read" : "")
                }
            }
        } catch { workspace.discard(additions); workspace.message = error.localizedDescription }
    }
}
