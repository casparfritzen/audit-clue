// EvidenceExtractor.swift
// Reads original evidence off the UI thread using PDFKit, Vision and bounded native file parsers.
import Foundation
import CryptoKit
import PDFKit
import Vision
import ImageIO

enum EvidenceExtractor {
    /// Extracts evidence from an immutable saved version and retains a fingerprint on parser failures.
    static func read(_ url: URL, ext: String) -> EvidenceRead {
        var digest: String?
        do {
            let data = try Data(contentsOf: url, options: .mappedIfSafe)
            guard data.count <= IntakeBounds.fileBytes else { throw EvidenceFailure("File exceeds 64 MB.") }
            digest = SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
            try Task.checkCancellation()
            var result: EvidenceRead
            switch ext {
            case "csv", "tsv":
                result = try EvidenceTableReader.csv(data, delimiter: ext == "csv" ? 44 : 9, parser: ext.uppercased() + " parser")
            case "gz":
                let csv = try EvidenceTableReader.inflateBytes(data, gzip: true, limit: IntakeBounds.expandedBytes)
                result = try EvidenceTableReader.csv(csv, parser: "Gzip and CSV parser")
            case "xlsx": result = try EvidenceTableReader.workbook(data)
            case "txt","eml","htm","html":
                let sample = data.prefix(512 * 1024)
                guard !sample.contains(0), let text = String(data: sample, encoding: .utf8) ?? String(data: sample, encoding: .isoLatin1) else {
                    throw EvidenceFailure("Unsupported text encoding.")
                }
                result = textResult(text, parser: ext == "eml" ? "Email headers" : "Text preview", email: ext == "eml")
            case "pdf": result = try pdf(data)
            default:
                guard let source = CGImageSourceCreateWithData(data as CFData, nil),
                      let image = CGImageSourceCreateThumbnailAtIndex(source, 0, [
                        kCGImageSourceCreateThumbnailFromImageAlways: true, kCGImageSourceCreateThumbnailWithTransform: true,
                        kCGImageSourceThumbnailMaxPixelSize: 2800
                      ] as CFDictionary) else { throw EvidenceFailure("The image could not be decoded.") }
                result = try imageText(image)
            }
            result.digest = digest
            return result
        } catch { return EvidenceRead(outcome: .failed, summary: error.localizedDescription, digest: digest) }
    }

    /// Keeps inert text and visibly labeled fields; a key and value must both occur in the source.
    private static func textResult(_ text: String, parser: String, email: Bool = false) -> EvidenceRead {
        let clipped = String(text.prefix(IntakeBounds.textPreview)).trimmingCharacters(in: .whitespacesAndNewlines)
        var fields: [EvidenceField] = []
        let header = email ? (text.replacingOccurrences(of: "\r\n", with: "\n").components(separatedBy: "\n\n").first ?? "") : clipped
        let input = email ? header.replacingOccurrences(of: "\\n[\\t ]+", with: " ", options: .regularExpression) : header
        for line in input.components(separatedBy: .newlines).prefix(100) {
            guard let colon = line.firstIndex(of: ":") else { continue }
            let key = line[..<colon].trimmingCharacters(in: .whitespaces)
            let value = line[line.index(after: colon)...].trimmingCharacters(in: .whitespaces)
            guard !key.isEmpty, key.count <= 45, key.first?.isLetter == true, !value.isEmpty,
                  !email || ["from","to","subject","date"].contains(key.lowercased()),
                  !fields.contains(where: { $0.label == key }) else { continue }
            fields.append(.init(label: key, value: String(value.prefix(768))))
            if fields.count == 24 { break }
        }
        return EvidenceRead(outcome: clipped.isEmpty ? .empty : .extracted,
                            summary: clipped.isEmpty ? "No text found" : "Text preview · \(clipped.count.formatted()) characters",
                            parser: parser, fields: fields, text: clipped)
    }

    /// Uses text-layer extraction first and applies on-device OCR to scanned pages.
    private static func pdf(_ data: Data) throws -> EvidenceRead {
        guard let document = PDFDocument(data: data), !document.isLocked, document.pageCount > 0 else {
            throw EvidenceFailure("PDF is locked or unreadable.")
        }
        var text = "", readPages = 0, ocrPages = 0
        let limit = min(document.pageCount, 40)
        for i in 0..<limit {
            try Task.checkCancellation()
            guard let page = document.page(at: i) else { continue }
            var content = page.string?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
            if content.isEmpty {
                let result: EvidenceRead? = autoreleasepool {
                    let bounds = page.bounds(for: .cropBox)
                    guard bounds.width.isFinite, bounds.height.isFinite, bounds.width > 0, bounds.height > 0 else { return nil }
                    let scale = 1800 / max(bounds.width, bounds.height)
                    let size = CGSize(width: max(1, bounds.width * scale), height: max(1, bounds.height * scale))
                    guard let cg = page.thumbnail(of: size, for: .cropBox).cgImage else { return nil }
                    return try? imageText(cg)
                }
                if let result, !result.text.isEmpty { content = result.text; ocrPages += 1 }
            }
            if !content.isEmpty {
                readPages += 1
                let space = max(0, IntakeBounds.textPreview - text.count - 2)
                if space > 0 { text += (text.isEmpty ? "" : "\n\n") + content.prefix(space) }
            }
        }
        var result = textResult(text, parser: ocrPages > 0 ? "PDFKit and on-device OCR" : "PDF text layer")
        if readPages == 0 { result.outcome = .failed }
        else if readPages < document.pageCount { result.outcome = .partial }
        else if ocrPages > 0 { result.outcome = .recognized }
        result.summary = "\(readPages) of \(document.pageCount) pages with readable text" + (limit < document.pageCount ? " · first \(limit) inspected" : "")
        result.fields.insert(.init(label: "Pages", value: String(document.pageCount)), at: 0)
        return result
    }

    /// Requests accurate OCR, retaining each observed confidence only alongside recognized text.
    private static func imageText(_ image: CGImage) throws -> EvidenceRead {
        let request = VNRecognizeTextRequest()
        request.recognitionLevel = .accurate
        request.usesLanguageCorrection = true
        try VNImageRequestHandler(cgImage: image).perform([request])
        let lines = (request.results ?? []).compactMap { $0.topCandidates(1).first }
        guard !lines.isEmpty else { throw EvidenceFailure("On-device OCR could not read any text.") }
        var result = textResult(lines.map(\.string).joined(separator: "\n"), parser: "On-device OCR")
        result.outcome = .recognized
        result.summary = "\(lines.count) lines read by OCR"
        result.fields = lines.prefix(24).enumerated().map { index, line in
            EvidenceField(label: "Line \(index + 1)", value: String(line.string.prefix(768)), confidence: line.confidence)
        }
        return result
    }
}
