// ImageDocView.swift
// Raster view (`kind: "image"`), ported from `frontend/src/components/docview/ImageDocView.tsx`.
// JPEG/PNG scans and server-rasterized PDF pages load only from server paths under `/api/`
// (`/api/datasets/{ds}/pbc/documents/{doc_id}/image/{page}`). Model-read quotes appear beside
// the page labelled as read from the image; extracted PDF text appears below with highlights.

import SwiftUI
import UIKit

/// Renders one raster page, model-read quotes and optional extracted text.
struct ImageDocView: View {
    @Environment(WorkbenchStore.self) private var store
    let view: ImageView
    let filename: String
    let pageIndex: Int
    let zoom: Double
    let readingModel: String?
    let quotes: [IndexedQuote]
    let activeQuoteIndex: Int?
    @State private var image: Loadable<UIImage> = .idle
    @State private var attempt = 0
    @State private var textExpanded = false

    private var page: String? {
        view.pages.indices.contains(pageIndex) ? view.pages[pageIndex] : view.pages.first
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            pageView
            modelQuotes
            extractedText
        }
        .task(id: "\(page ?? "none")#\(attempt)") { await load() }
        .onChange(of: activeQuoteIndex, initial: true) { _, index in
            if let index, quotes.contains(where: { $0.index == index && $0.quote.verified == .textMatch }) {
                textExpanded = true
            }
        }
    }

    @ViewBuilder
    private var pageView: some View {
        if view.pages.isEmpty {
            Text("No raster page image is available for this exhibit.")
                .font(Theme.ui(14)).foregroundStyle(Theme.ink3)
        } else if let page, !APIClient.isLoadableImagePath(page) {
            Banner(tone: .warn, title: "Page image unavailable.",
                   detail: "The server returned a page path outside /api/, so the app will not load it.")
        } else if let uiImage = image.value {
            Color.clear
                .aspectRatio(uiImage.size.width / max(uiImage.size.height * zoom, 1), contentMode: .fit)
                .overlay {
                    GeometryReader { geometry in
                        ScrollView(.horizontal) {
                            Image(uiImage: uiImage).resizable().scaledToFit()
                                .frame(width: geometry.size.width * zoom)
                                .overlay(RoundedRectangle(cornerRadius: 4).strokeBorder(Theme.cardBorder))
                                .accessibilityLabel("\(filename) page \(pageIndex + 1)")
                        }
                        .frame(width: geometry.size.width, alignment: .center)
                    }
                }
        } else if let message = image.errorMessage {
            VStack(alignment: .leading, spacing: 6) {
                Banner(tone: .bad, title: "Page \(pageIndex + 1) failed to load.", detail: message)
                Button("Retry") { attempt += 1 }.buttonStyle(SecondaryButtonStyle())
            }
        } else {
            HStack(spacing: 8) {
                ProgressView().controlSize(.small)
                Text("Loading page \(pageIndex + 1)…").font(Theme.ui(13)).foregroundStyle(Theme.ink3)
            }
            .frame(maxWidth: .infinity, minHeight: 200)
            .background(Theme.surfaceSubtle)
        }
    }

    @ViewBuilder
    private var modelQuotes: some View {
        let modelRead = quotes.filter { $0.quote.verified == .modelReadImage }
        if !modelRead.isEmpty {
            VStack(alignment: .leading, spacing: 8) {
                HStack {
                    Text("Read from the image").font(Theme.ui(13, weight: .semibold)).foregroundStyle(Theme.ink)
                    Spacer()
                    Text(readingModel ?? "model unknown").font(Theme.mono(12)).foregroundStyle(Theme.ink3)
                }
                ForEach(modelRead) { quote in
                    Label("“\(quote.quote.text)”", systemImage: "\(quote.index + 1).circle")
                        .font(Theme.ui(14, weight: .semibold)).foregroundStyle(Theme.ink)
                        .padding(10)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .background(activeQuoteIndex == quote.index ? Theme.roseRow : Theme.canvas,
                                    in: RoundedRectangle(cornerRadius: 6))
                        .overlay(RoundedRectangle(cornerRadius: 6).strokeBorder(Theme.roseInk))
                        .id("quote-\(quote.index)")
                }
                Text("No text layer backs this line. It was read from the image by the model.")
                    .font(Theme.ui(12)).foregroundStyle(Theme.ink3)
            }
        }
    }

    @ViewBuilder
    private var extractedText: some View {
        if let text = view.text, !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            DisclosureGroup("Text in this file", isExpanded: $textExpanded) {
                VStack(alignment: .leading, spacing: 2) {
                    ForEach(Array(text.components(separatedBy: "\n").enumerated()), id: \.offset) { index, line in
                        let matches = Highlight.rowMatches([line], quotes: quotes)
                        HighlightedText.make(line, quotes: quotes, activeQuoteIndex: activeQuoteIndex)
                            .font(Theme.mono(13)).foregroundStyle(Theme.inkBody)
                            .fixedSize(horizontal: false, vertical: true)
                            .id(matches.first.map { "quote-\($0)" } ?? "line-\(index)")
                    }
                }
                .padding(.top, 6)
            }
            .font(Theme.ui(14, weight: .medium))
        }
    }

    /// Loads and decodes the selected raster page from an allowed API path.
    private func load() async {
        guard let page, APIClient.isLoadableImagePath(page) else { return }
        image = .loading(previous: nil)
        do {
            let data = try await store.client.imageData(path: page)
            guard !Task.isCancelled else { return }
            if let decoded = UIImage(data: data) {
                image = .loaded(decoded)
            } else {
                image = .failed(message: "The server sent \(data.count) bytes that are not an image.", previous: nil)
            }
        } catch {
            guard !Task.isCancelled else { return }
            image = .failure(error, previous: nil)
        }
    }
}
