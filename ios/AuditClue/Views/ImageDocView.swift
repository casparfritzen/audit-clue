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
    }

    @ViewBuilder
    private var pageView: some View {
        if view.pages.isEmpty {
            Text("No raster page image is available for this exhibit.")
                .font(.system(size: 14)).foregroundStyle(Theme.ink3)
        } else if let page, !APIClient.isLoadableImagePath(page) {
            Banner(tone: .warn, title: "Page image unavailable.",
                   detail: "The server returned a page path outside /api/, so the app will not load it.")
        } else if let uiImage = image.value {
            Image(uiImage: uiImage)
                .resizable()
                .scaledToFit()
                .frame(maxWidth: .infinity)
                .scaleEffect(zoom, anchor: .top)
                .frame(height: nil)
                .overlay(RoundedRectangle(cornerRadius: 4).stroke(Theme.cardBorder))
                .accessibilityLabel("\(filename) page \(pageIndex + 1)")
        } else if let message = image.errorMessage {
            VStack(alignment: .leading, spacing: 6) {
                Banner(tone: .bad, title: "Page \(pageIndex + 1) failed to load.", detail: message)
                Button("Retry") { attempt += 1 }.buttonStyle(SecondaryButtonStyle())
            }
        } else {
            HStack(spacing: 8) {
                ProgressView().controlSize(.small)
                Text("Loading page \(pageIndex + 1)…").font(.system(size: 13)).foregroundStyle(Theme.ink3)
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
                    Text("Read from the image").font(.system(size: 13, weight: .semibold)).foregroundStyle(Theme.ink)
                    Spacer()
                    Text(readingModel ?? "model unknown").font(Theme.mono(12)).foregroundStyle(Theme.ink3)
                }
                ForEach(modelRead) { quote in
                    Text("“\(quote.quote.text)”")
                        .font(.system(size: 14, weight: .semibold)).foregroundStyle(Theme.ink)
                        .padding(10)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .background(activeQuoteIndex == quote.index ? Theme.roseRow : Theme.canvas,
                                    in: RoundedRectangle(cornerRadius: 6))
                        .id("quote-\(quote.index)")
                }
                Text("No text layer backs this line. It was read from the image by the model.")
                    .font(.system(size: 12)).foregroundStyle(Theme.ink3)
            }
        }
    }

    @ViewBuilder
    private var extractedText: some View {
        if let text = view.text, !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            DisclosureGroup("Text in this file") {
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
            .font(.system(size: 14, weight: .medium))
        }
    }

    private func load() async {
        guard let page, APIClient.isLoadableImagePath(page) else { return }
        image = .loading(previous: nil)
        do {
            let data = try await store.client.imageData(path: page)
            if let decoded = UIImage(data: data) {
                image = .loaded(decoded)
            } else {
                image = .failed(message: "The server sent \(data.count) bytes that are not an image.", previous: nil)
            }
        } catch {
            image = .failure(error, previous: nil)
        }
    }
}
