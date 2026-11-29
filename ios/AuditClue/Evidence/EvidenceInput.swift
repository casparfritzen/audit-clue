// EvidenceInput.swift
// System file and photo pickers and VisionKit’s multi-page scan, shared by intake and the library.
import SwiftUI
import PhotosUI
import VisionKit
import UniformTypeIdentifiers
import AVFoundation
import ImageIO

enum EvidenceInputKind: String, CaseIterable, Identifiable {
    case scan, photos, files
    var id: Self { self }
    var title: String { switch self { case .scan: "Scan"; case .photos: "Photos"; case .files: "Files" } }
    var fullTitle: String { switch self { case .scan: "Scan with camera"; case .photos: "Photo library"; case .files: "Files" } }
    var help: String { switch self { case .scan: "Save one or more pages as a PDF."; case .photos: "Choose photos of documents."; case .files: "Import ledgers, records and documents." } }
    var symbol: String { switch self { case .scan: "document.viewfinder"; case .photos: "photo.on.rectangle"; case .files: "folder" } }
}

/// Copies a selected photo while PhotosUI’s temporary transfer grant remains valid.
private struct EvidencePhoto: Transferable {
    let url: URL
    static var transferRepresentation: some TransferRepresentation {
        FileRepresentation(importedContentType: .image) { file in
            let size = try file.file.resourceValues(forKeys: [.fileSizeKey]).fileSize ?? 0
            guard size > 0 && size <= IntakeBounds.fileBytes else { throw EvidenceFailure("Photo exceeds the 64 MB limit or is empty.") }
            let temp = FileManager.default.temporaryDirectory.appending(path: UUID().uuidString)
            try FileManager.default.createDirectory(at: temp, withIntermediateDirectories: true)
            var name = file.file.lastPathComponent
            let ext = file.file.pathExtension.lowercased()
            if !IntakeBounds.supported.contains(ext),
               let source = CGImageSourceCreateWithURL(file.file as CFURL, nil),
               let identifier = CGImageSourceGetType(source) as String?,
               let inferred = UTType(identifier)?.preferredFilenameExtension {
                name = "Photo-" + String(temp.lastPathComponent.prefix(8)) + "." + inferred
            }
            let output = temp.appending(path: name)
            do { try FileManager.default.copyItem(at: file.file, to: output) }
            catch { try? FileManager.default.removeItem(at: temp); throw error }
            return EvidencePhoto(url: output)
        }
    }
}

struct EvidenceInput: ViewModifier {
    @Environment(EvidenceWorkspace.self) private var workspace
    @Binding var request: EvidenceInputKind?
    var multiple = true
    let receive: ([URL]) -> Void
    let report: (String) -> Void
    @State private var importing = false
    @State private var photoPicker = false
    @State private var scanning = false
    @State private var photos: [PhotosPickerItem] = []
    @State private var origin = ""

    /// Each picker returns an actual, locally accessible source URL.
    func body(content: Content) -> some View {
        content
            .onChange(of: request) { _, new in
                guard let new else { return }
                origin = workspace.scopeKey
                request = nil
                switch new {
                case .files: importing = true
                case .photos: photoPicker = true
                case .scan:
                    guard VNDocumentCameraViewController.isSupported else { report("Document scanning requires a supported camera. Choose Photos or Files on this device."); return }
                    let access = AVCaptureDevice.authorizationStatus(for: .video)
                    guard access != .denied && access != .restricted else { report("Camera access is off. Enable it in Settings or choose Photos or Files."); return }
                    scanning = true
                }
            }
            .fileImporter(isPresented: $importing, allowedContentTypes: [.data], allowsMultipleSelection: multiple) { result in
                guard origin == workspace.scopeKey else { return }
                switch result {
                case .success(let urls): receive(urls)
                case .failure(let error): if (error as NSError).code != NSUserCancelledError { report(error.localizedDescription) }
                }
            }
            .photosPicker(isPresented: $photoPicker, selection: $photos, maxSelectionCount: multiple ? IntakeBounds.fileCount : 1, matching: .images)
            .onChange(of: photos) { _, chosen in
                guard !chosen.isEmpty else { return }
                let original = origin
                photos = []
                Task {
                    var sources: [EvidencePhoto] = []
                    var bytes = 0
                    defer { for item in sources { try? FileManager.default.removeItem(at: item.url.deletingLastPathComponent()) } }
                    do {
                        for item in chosen {
                            guard let transfer = try await item.loadTransferable(type: EvidencePhoto.self) else { throw EvidenceFailure("The selected photo is unavailable.") }
                            sources.append(transfer)
                            bytes += try transfer.url.resourceValues(forKeys: [.fileSizeKey]).fileSize ?? 0
                            if bytes > IntakeBounds.caseBytes { throw EvidenceFailure("Selected photos exceed the 256 MB case limit.") }
                        }
                        if workspace.scopeKey == original { receive(sources.map(\.url)) }
                    } catch { if workspace.scopeKey == original { report(error.localizedDescription) } }
                }
            }
            .fullScreenCover(isPresented: $scanning) {
                EvidenceScanner { result in
                    scanning = false
                    switch result {
                    case .success(let url):
                        guard let url else { return }
                        defer { try? FileManager.default.removeItem(at: url.deletingLastPathComponent()) }
                        if origin == workspace.scopeKey { receive([url]) }
                    case .failure(let error): if origin == workspace.scopeKey { report(error.localizedDescription) }
                    }
                }.ignoresSafeArea()
            }
    }
}

private struct EvidenceScanner: UIViewControllerRepresentable {
    let finish: (Result<URL?, Error>) -> Void
    /// Creates the delegate that returns the scan result to the evidence picker.
    func makeCoordinator() -> Coordinator { Coordinator(finish: finish) }
    /// Creates the system document scanner and attaches its result delegate.
    func makeUIViewController(context: Context) -> VNDocumentCameraViewController {
        let controller = VNDocumentCameraViewController()
        controller.delegate = context.coordinator
        return controller
    }
    /// Keeps the active camera capture intact during SwiftUI updates.
    func updateUIViewController(_ uiViewController: VNDocumentCameraViewController, context: Context) {}

    @MainActor final class Coordinator: NSObject, @MainActor VNDocumentCameraViewControllerDelegate {
        let finish: (Result<URL?, Error>) -> Void
        /// Stores the completion handler for this scan session.
        init(finish: @escaping (Result<URL?, Error>) -> Void) { self.finish = finish }
        /// Closes the scanner without creating an evidence file.
        func documentCameraViewControllerDidCancel(_ controller: VNDocumentCameraViewController) { finish(.success(nil)) }
        /// Returns a camera failure to the picker for display.
        func documentCameraViewController(_ controller: VNDocumentCameraViewController, didFailWithError error: Error) { finish(.failure(error)) }

        /// Draws each corrected scan to its own PDF page and preserves the page order.
        func documentCameraViewController(_ controller: VNDocumentCameraViewController, didFinishWith scan: VNDocumentCameraScan) {
            guard scan.pageCount > 0 else { finish(.success(nil)); return }
            let folder = FileManager.default.temporaryDirectory.appending(path: UUID().uuidString)
            do {
                try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
                let url = folder.appending(path: "Scan-\(Date().formatted(.iso8601.year().month().day())).pdf")
                let renderer = UIGraphicsPDFRenderer(bounds: CGRect(x: 0, y: 0, width: 612, height: 792))
                try renderer.writePDF(to: url) { context in
                    for i in 0..<scan.pageCount {
                        autoreleasepool {
                            let page = scan.imageOfPage(at: i)
                            let size = page.size
                            let scale = 792 / max(1, max(size.width, size.height))
                            let bounds = CGRect(x: 0, y: 0, width: size.width * scale, height: size.height * scale)
                            context.beginPage(withBounds: bounds, pageInfo: [:])
                            page.draw(in: bounds)
                        }
                    }
                }
                finish(.success(url))
            } catch {
                try? FileManager.default.removeItem(at: folder)
                finish(.failure(error))
            }
        }
    }
}
