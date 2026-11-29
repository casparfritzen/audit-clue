// DocumentViewerView.swift
// Exhibit viewer (right column on iPad, pushed screen on iPhone), ported from
// `frontend/src/components/DocumentViewer.tsx`: lettered exhibit tabs, page switcher for raster
// PDFs, zoom steps, a file-details popover (filename, Entry, type, document ID, SHA-256), and
// scroll-to-quote. Documents render only through the safe views (text, native grid, raster
// image); supplied HTML is never rendered in a web view.

import SwiftUI

/// Viewer for the held exhibits of the selected scheme.
struct DocumentViewerView: View {
    @Environment(WorkbenchStore.self) private var store
    @Environment(WorkbenchUIState.self) private var ui
    @State private var zoom: Double = 1
    @State private var pageByDoc: [String: Int] = [:]
    @State private var infoOpen = false
    @State private var state: Loadable<DocViewResponse> = .idle
    @State private var attempt = 0

    var body: some View {
        Group {
            if let lead = store.lead {
                viewer(lead)
            } else if store.hardFailure && store.leads.value == nil {
                StateMessage(title: "Backend offline", detail: "No exhibits can load while the API is unreachable.")
            } else {
                StateMessage(title: "No scheme selected", detail: "Select a scheme in the queue.")
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .background(Theme.paper)
    }

    /// Displays the selected held document or routes the operator to entries when the scheme has none.
    @ViewBuilder
    private func viewer(_ lead: LeadDetail) -> some View {
        if let docId = ui.documentId(for: lead, dataset: store.dataset),
           let index = lead.documents.firstIndex(where: { $0.documentId == docId }) {
            let doc = lead.documents[index]
            VStack(spacing: 0) {
                tabs(lead, activeId: doc.documentId)
                fileControls(doc)
                exhibit(lead, doc: doc, index: index)
            }
            .task(id: "\(store.dataset.rawValue):\(doc.documentId):\(attempt)") { await load(doc) }
        } else {
            StateMessage(title: "No exhibits yet",
                         detail: "Pull one entry to request its source documents. The ledger names alone are not evidence.") {
                Button("Go to Entries") {
                    ui.setTab(.entries, lead: lead, dataset: store.dataset)
                    ui.compactColumn = .content
                }
                .buttonStyle(SecondaryButtonStyle())
                .padding(.top, 6)
            }
        }
    }

    /// Keeps exhibit letters in the same order as the scheme’s held documents.
    private func tabs(_ lead: LeadDetail, activeId: String) -> some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 4) {
                ForEach(Array(lead.documents.enumerated()), id: \.element.documentId) { index, doc in
                    let active = doc.documentId == activeId
                    Button {
                        ui.openDocument(doc.documentId, lead: lead, dataset: store.dataset)
                    } label: {
                        HStack(spacing: 6) {
                            Text(DocHelpers.exhibitLetter(index)).font(Theme.mono(14, weight: .semibold))
                            if active { Text(DocHelpers.displayName(doc.filename)).font(Theme.ui(14, weight: .medium)) }
                        }
                        .foregroundStyle(active ? Theme.roseInk : Theme.ink2)
                        .padding(.horizontal, 10).frame(minWidth: 44, minHeight: 44)
                        .background(active ? Theme.roseRow : Theme.paper, in: RoundedRectangle(cornerRadius: 10))
                        .overlay(RoundedRectangle(cornerRadius: 10).strokeBorder(active ? .clear : Theme.cardBorder))
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("Exhibit \(DocHelpers.exhibitLetter(index)), \(doc.filename)")
                    .accessibilityAddTraits(active ? .isSelected : [])
                }
            }
            .padding(.horizontal, 12).padding(.top, 12)
        }
    }

    /// Offers page navigation, zoom and file metadata alongside the original filename.
    private func fileControls(_ doc: DocMeta) -> some View {
        HStack(spacing: 5) {
            Text(doc.filename).font(Theme.mono(12)).foregroundStyle(Theme.mute).lineLimit(2).textSelection(.enabled)
            Spacer(minLength: 0)
            if case .image(let view) = state.value?.view, view.pages.count > 1 {
                let page = currentPage(doc, count: view.pages.count)
                Button { pageByDoc[doc.documentId] = max(0, page - 1) } label: { Image(systemName: "chevron.left").frame(width: 44, height: 44) }
                    .disabled(page <= 0)
                    .accessibilityLabel("Previous page")
                Text("\(page + 1)/\(view.pages.count)").font(Theme.mono(13))
                Button { pageByDoc[doc.documentId] = min(view.pages.count - 1, page + 1) } label: { Image(systemName: "chevron.right").frame(width: 44, height: 44) }
                    .disabled(page >= view.pages.count - 1)
                    .accessibilityLabel("Next page")
            }
            Menu {
                Button("File details") { infoOpen = true }
                Divider()
                ForEach(Config.zoomLevels, id: \.self) { level in
                    Button("\(Int(level * 100))%") { zoom = level }
                }
            } label: {
                Image(systemName: "ellipsis.circle").frame(width: 44, height: 44)
            }
            .accessibilityLabel("Exhibit options, zoom \(Int(zoom * 100)) percent")
                .popover(isPresented: $infoOpen) { fileDetails(doc).presentationCompactAdaptation(.popover) }
        }.padding(.horizontal, 12)
    }

    /// Clamps a remembered page selection to the current raster page count.
    private func currentPage(_ doc: DocMeta, count: Int) -> Int {
        max(0, min(count - 1, pageByDoc[doc.documentId] ?? 0))
    }

    /// Shows the exhibit’s source entry and identifiers for tracing the document.
    private func fileDetails(_ doc: DocMeta) -> some View {
        let diagnostic = store.lead?.entries.first(where: \.diagnostic)
        let source = diagnostic?.entryNumber == doc.entryNumber ? "PBC request · diagnostic entry" : "PBC request · related entry"
        return Grid(alignment: .leading, horizontalSpacing: 12, verticalSpacing: 6) {
            detailRow("File", doc.filename)
            detailRow("Entry", doc.entryNumber)
            detailRow("Type", doc.contentType)
            detailRow("Document", doc.documentId)
            detailRow("SHA-256", doc.sha256.isEmpty ? "—" : "\(doc.sha256.prefix(16))…")
            detailRow("Source", source)
        }
        .padding(16)
        .frame(minWidth: 300)
    }

    private func detailRow(_ label: String, _ value: String) -> some View {
        GridRow {
            Text(label).font(Theme.ui(13)).foregroundStyle(Theme.ink3)
            Text(value).font(Theme.mono(13)).foregroundStyle(Theme.ink).textSelection(.enabled)
        }
    }

    /// Limits visible quote highlights and jump targets to the selected document.
    private func exhibit(_ lead: LeadDetail, doc: DocMeta, index: Int) -> some View {
        let quotes = Highlight.locatable(Highlight.indexQuotes(lead.reading), documentId: doc.documentId)
        let active = ui.activeQuote.flatMap { $0.quote.documentId == doc.documentId ? $0 : nil }
        return ScrollViewReader { proxy in
            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    if let active, active.quote.verified == .notFound {
                        Banner(tone: .bad, title: "Quote not found in this exhibit.", detail: active.quote.text)
                    }
                    body(for: lead, doc: doc, quotes: quotes, active: active)
                }
                .padding(16)
                .padding(.bottom, 60)
            }
            .onChange(of: ui.quoteJumpSeq, initial: true) { scrollToActive(proxy) }
            .onChange(of: state.isSettled) { scrollToActive(proxy) }
        }
    }

    /// Scrolls to the current quote after the exhibit has finished loading.
    private func scrollToActive(_ proxy: ScrollViewProxy) {
        guard let active = ui.activeQuote, state.isSettled else { return }
        Task {
            try? await Task.sleep(for: .milliseconds(150))
            withAnimation { proxy.scrollTo("quote-\(active.index)", anchor: .center) }
        }
    }

    /// Selects the native renderer from the document response and exposes retry on a failed load.
    @ViewBuilder
    private func body(for lead: LeadDetail, doc: DocMeta, quotes: [IndexedQuote], active: IndexedQuote?) -> some View {
        if let message = state.errorMessage, state.value == nil {
            VStack(alignment: .leading, spacing: 8) {
                Banner(tone: .bad, title: "\(doc.filename) unavailable", detail: message)
                Button("Retry exhibit") { attempt += 1 }.buttonStyle(SecondaryButtonStyle())
            }
        } else if let response = state.value, response.documentId == doc.documentId {
            switch response.view {
            case .table(let view):
                TableDocView(view: view, lead: lead, quotes: quotes, activeQuoteIndex: active?.index, zoom: zoom)
            case .text(let blocks):
                TextDocView(blocks: blocks, lead: lead, quotes: quotes, activeQuoteIndex: active?.index, zoom: zoom)
            case .image(let view):
                ImageDocView(view: view, filename: doc.filename,
                             pageIndex: currentPage(doc, count: view.pages.count), zoom: zoom,
                             readingModel: lead.reading?.model, quotes: quotes, activeQuoteIndex: active?.index)
            case .unsupported(let kind):
                Banner(tone: .warn, title: "Unsupported exhibit view", detail: "The server returned view kind “\(kind)”.")
            }
        } else {
            VStack(alignment: .leading, spacing: 10) {
                HStack(spacing: 8) {
                    ProgressView().controlSize(.small)
                    Text("Loading \(doc.filename)…").font(Theme.ui(13)).foregroundStyle(Theme.ink3)
                }
                ForEach(0..<6, id: \.self) { row in
                    RoundedRectangle(cornerRadius: 4).fill(Theme.line)
                        .frame(maxWidth: row % 2 == 0 ? .infinity : 260, minHeight: 12, maxHeight: 12)
                }
            }
        }
    }

    /// Reuses the cached exhibit or stores a fresh response while its dataset and backend still match.
    private func load(_ doc: DocMeta) async {
        let origin = store.backendURL
        let dataset = store.dataset
        let key = "\(dataset.rawValue):\(doc.documentId)"
        if let cached = store.documentCache[key] {
            state = .loaded(cached)
            return
        }
        state = .loading(previous: nil)
        do {
            let response = try await store.client.documentView(dataset, documentId: doc.documentId)
            guard !Task.isCancelled, store.dataset == dataset, store.backendURL == origin else { return }
            store.documentCache[key] = response
            state = .loaded(response)
        } catch {
            guard !Task.isCancelled else { return }
            state = .failure(error, previous: nil)
        }
    }
}
