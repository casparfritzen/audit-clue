// EvidenceSource.swift
// Read-only original PDF/image rendering, bounded table and text previews, and authenticated gateway pages.
import SwiftUI
import PDFKit
import ImageIO

struct LocalEvidenceSource: View {
    @Environment(EvidenceWorkspace.self) private var workspace
    let file: LocalEvidence
    @State private var selectedVersion: UUID?
    @State private var historical: EvidenceRead?
    private var version: SourceVersion { file.versions.first { $0.id == selectedVersion } ?? file.current }
    private var extracted: EvidenceRead? { version.id == file.current.id ? file.read : historical }
    private var sourceURL: URL? { try? workspace.url(for: version) }
    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            if file.versions.count > 1 {
                Picker("Source version", selection: Binding(get: { version.id }, set: { selectedVersion = $0; historical = nil })) {
                    ForEach(Array(file.versions.enumerated()), id: \.element.id) { i, value in
                        Text("v\(i + 1) · \(value.filename)").tag(value.id)
                    }
                }.pickerStyle(.menu)
            }
            if let url = sourceURL {
                switch version.ext {
                case "pdf": PDFSourcePage(url: url).frame(minHeight: 410).id(version.id)
                case "jpeg","jpg","png","heic","heif","tif","tiff": LocalSourceImage(url: url).id(version.id)
                default:
                    if let read = extracted {
                        if !read.columns.isEmpty {
                            EvidenceTablePreview(columns: read.columns, rows: read.preview, highlights: read.fields.filter(\.confirmed).map(\.value),
                                                 footnote: "Showing \(read.preview.count) of \(read.rows.formatted()) source rows.")
                        } else if !read.text.isEmpty {
                            SourceText(text: read.text, highlights: read.fields.map(\.value))
                        } else {
                            Text("No source preview is available. The original file is retained on this device.").font(Theme.ui(14)).foregroundStyle(Theme.ink3)
                        }
                    } else { ProgressView("Reading saved version…") }
                }
                if ["pdf","jpeg","jpg","png","heic","heif","tif","tiff"].contains(version.ext), let read = extracted, !read.text.isEmpty {
                    DisclosureGroup("Text in this file") { SourceText(text: read.text, highlights: read.fields.map(\.value)) }
                }
            }
        }.onChange(of: file.current.id) { selectedVersion = nil; historical = nil }
        .task(id: version.id) {
            guard version.id != file.current.id, let url = sourceURL else { return }
            let ext = version.ext
            let job = Task.detached { EvidenceExtractor.read(url, ext: ext) }
            let result = await withTaskCancellationHandler { await job.value } onCancel: { job.cancel() }
            if !Task.isCancelled { historical = result }
        }
    }
}

private struct PDFSourcePage: UIViewRepresentable {
    let url: URL
    /// Opens the selected PDF version in a continuously scrolling document view.
    func makeUIView(context: Context) -> PDFView {
        let pdf = PDFView()
        pdf.document = PDFDocument(url: url)
        pdf.autoScales = true
        pdf.displayMode = .singlePageContinuous
        pdf.displayDirection = .vertical
        return pdf
    }
    /// Keeps the current page and zoom while the same source version is displayed.
    func updateUIView(_ view: PDFView, context: Context) {}
}

private struct LocalSourceImage: View {
    let url: URL
    @State private var image: UIImage?
    @State private var failed = false
    var body: some View {
        Group {
            if let image { Image(uiImage: image).resizable().scaledToFit().accessibilityLabel("Original document image") }
            else if failed { Text("Original image could not be decoded.") }
            else { ProgressView("Loading image…") }
        }.task(id: url) {
            let data: CGImage? = await Task.detached {
                guard let source = CGImageSourceCreateWithURL(url as CFURL,nil) else { return nil }
                return CGImageSourceCreateThumbnailAtIndex(source,0, [kCGImageSourceCreateThumbnailFromImageAlways:true,
                    kCGImageSourceCreateThumbnailWithTransform:true,kCGImageSourceThumbnailMaxPixelSize:2400] as CFDictionary)
            }.value
            if !Task.isCancelled { image = data.map { UIImage(cgImage: $0) }; failed = data == nil }
        }
    }
}

struct RemoteEvidenceSource: View {
    @Environment(WorkbenchStore.self) private var store
    @Environment(AuthService.self) private var auth
    let response: DocViewResponse
    let file: CatalogFile
    let highlights: [String]
    @State private var page = 0
    @State private var image: UIImage?
    @State private var error: String?
    @State private var attempt = 0
    var body: some View {
        switch response.view {
        case .table(let t):
            EvidenceTablePreview(columns: t.columns, rows: Array(t.rows.prefix(50)), highlights: highlights,
                                 footnote: "\(min(t.rows.count,50)) preview rows" + (t.truncated || t.rows.count > 50 ? " · source preview truncated" : ""))
        case .text(let blocks):
            let lines = blocks.prefix(300).map { block in switch block { case .paragraph(let s): s; case .row(let cells): cells.joined(separator: "   ") } }
            SourceText(text: String(lines.joined(separator: "\n\n").prefix(IntakeBounds.textPreview)), highlights: highlights)
        case .image(let source):
            VStack(spacing: 12) {
                if source.pages.count > 1 {
                    Stepper("Page \(page + 1) of \(source.pages.count)", value: $page, in: 0...(source.pages.count-1))
                }
                if let image { Image(uiImage: image).resizable().scaledToFit().accessibilityLabel("Source page \(page + 1)") }
                else if let error { Banner(tone: .warn,title: "Page unavailable",detail: error,actionLabel: "Retry",action: { attempt += 1 }) }
                else if source.pages.isEmpty { Text("No raster pages supplied.") }
                else { ProgressView("Loading page…") }
                if let text = source.text, !text.isEmpty { SourceText(text: text, highlights: highlights) }
            }.task(id: "\(page):\(attempt)") {
                image = nil; error = nil
                guard source.pages.indices.contains(page) else { return }
                do {
                    let data: Data
                    if case .released(let release) = file { data = try await ReleaseGateway.image(release.id, path: source.pages[page], auth: auth) }
                    else { data = try await store.client.imageData(path: source.pages[page]) }
                    guard let decoded = UIImage(data: data) else { throw EvidenceFailure("Invalid page image.") }
                    if !Task.isCancelled { image = decoded }
                } catch { if !Task.isCancelled { self.error = error.localizedDescription } }
            }
        case .unsupported(let type): Text("Unsupported source format · \(type)")
        }
    }
}

private struct SourceText: View {
    let text: String
    let highlights: [String]
    var body: some View {
        var attributed = AttributedString(text)
        for value in highlights.prefix(32) where !value.isEmpty {
            if let range = attributed.range(of: value) { attributed[range].backgroundColor = Theme.roseBg }
        }
        return Text(attributed).font(Theme.mono(13)).textSelection(.enabled)
            .frame(maxWidth: .infinity, alignment: .leading).padding(14).evidenceCard()
    }
}

private struct EvidenceTablePreview: View {
    let columns: [String]
    let rows: [[String]]
    let highlights: [String]
    let footnote: String
    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            ScrollView(.horizontal) {
                Grid(alignment: .leading, horizontalSpacing: 0, verticalSpacing: 0) {
                    GridRow { ForEach(Array(columns.enumerated()), id: \.offset) { _, col in cell(col, header: true) } }
                    ForEach(Array(rows.enumerated()), id: \.offset) { _, row in
                        Divider().gridCellUnsizedAxes(.horizontal)
                        GridRow { ForEach(Array(row.enumerated()), id: \.offset) { _, value in cell(value, header: false) } }
                    }
                }
            }.evidenceCard()
            Text(footnote).font(Theme.ui(13)).foregroundStyle(Theme.ink3)
        }
    }
    /// Renders a source-table cell and highlights values matched by the extraction.
    private func cell(_ value: String, header: Bool) -> some View {
        Text(value).font(Theme.mono(12, weight: header ? .semibold : .regular)).lineLimit(3)
            .frame(minWidth: 56,maxWidth: 220,alignment: .leading).padding(8)
            .background(highlights.contains(value) && !value.isEmpty ? Theme.roseBg : header ? Theme.selected : Color.clear)
            .textSelection(.enabled)
    }
}
