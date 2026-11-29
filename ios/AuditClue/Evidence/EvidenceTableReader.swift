// EvidenceTableReader.swift
// Bounded RFC-4180 tables, gzip journals and the first worksheet of an OpenXML workbook.
import Foundation
import zlib

enum EvidenceTableReader {
    /// Decodes one deflate stream, enforcing the expanded limit independently of archive headers.
    static func inflateBytes(_ data: Data, gzip: Bool, limit: Int) throws -> Data {
        var stream = z_stream()
        guard inflateInit2_(&stream, gzip ? 31 : -15, ZLIB_VERSION, Int32(MemoryLayout<z_stream>.size)) == Z_OK
        else { throw EvidenceFailure("Cannot open compressed data.") }
        defer { inflateEnd(&stream) }
        return try data.withUnsafeBytes { input in
            stream.next_in = UnsafeMutablePointer(mutating: input.bindMemory(to: Bytef.self).baseAddress)
            stream.avail_in = uInt(input.count)
            var output = Data()
            var block = [UInt8](repeating: 0, count: 64 * 1024)
            while true {
                try Task.checkCancellation()
                let result = block.withUnsafeMutableBufferPointer { buffer in
                    stream.next_out = buffer.baseAddress
                    stream.avail_out = uInt(buffer.count)
                    return inflate(&stream, Z_NO_FLUSH)
                }
                let size = block.count - Int(stream.avail_out)
                guard output.count + size <= limit else { throw EvidenceFailure("Expanded file exceeds the extraction limit.") }
                output.append(contentsOf: block.prefix(size))
                if result == Z_STREAM_END {
                    guard stream.avail_in == 0 else { throw EvidenceFailure("The archive contains additional compressed data.") }
                    return output
                }
                guard result == Z_OK, size != 0 || stream.avail_in > 0 else { throw EvidenceFailure("Incomplete compressed file.") }
            }
        }
    }

    /// Scans all records, keeping the header, exact count and a small sample.
    static func csv(_ data: Data, delimiter: UInt8 = 44, parser: String) throws -> EvidenceRead {
        var table = EvidenceTable()
        var record: [String] = []
        var cell: [UInt8] = []
        var quoted = false, closed = false, skipLF = false
        /// Validates the decoded cell and appends its bounded preview to the current row.
        func endCell() throws {
            guard record.count < IntakeBounds.maxColumns, let value = String(bytes: cell, encoding: .utf8)
            else { throw EvidenceFailure("Invalid UTF-8 or too many columns in a table row.") }
            record.append(String(value.prefix(768)))
            cell.removeAll(keepingCapacity: true)
            closed = false
        }
        /// Commits a nonblank record after checking its width against the header.
        func endRow() throws {
            try endCell()
            if record.count > 1 || !record[0].trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                if !table.columns.isEmpty && record.count != table.columns.count {
                    throw EvidenceFailure("A row has a different column count from the header.")
                }
                try table.accept(record)
            }
            record.removeAll(keepingCapacity: true)
        }
        let start = data.starts(with: [0xef,0xbb,0xbf]) ? 3 : 0
        for (index, byte) in data.dropFirst(start).enumerated() {
            if index.isMultiple(of: 65536) { try Task.checkCancellation() }
            if skipLF { skipLF = false; if byte == 10 { continue } }
            guard byte != 0 else { throw EvidenceFailure("The table contains binary data.") }
            if quoted {
                if byte == 34 { quoted = false; closed = true } else { cell.append(byte) }
            } else if byte == delimiter { try endCell() }
            else if byte == 10 || byte == 13 { try endRow(); skipLF = byte == 13 }
            else if byte == 34 && closed { cell.append(byte); closed = false; quoted = true }
            else if byte == 34 && cell.isEmpty { quoted = true }
            else {
                guard !closed && byte != 34 else { throw EvidenceFailure("Invalid quoting in a table cell.") }
                cell.append(byte)
            }
            guard cell.count <= IntakeBounds.cellBytes else { throw EvidenceFailure("A table cell exceeds the extraction limit.") }
        }
        guard !quoted else { throw EvidenceFailure("A quoted table cell was never closed.") }
        if closed || !record.isEmpty || !cell.isEmpty { try endRow() }
        return try table.result(parser: parser)
    }

    /// Uses central-directory sizes and validates the ZIP member and CRC before reading XML.
    static func workbook(_ data: Data) throws -> EvidenceRead {
        let archive = try WorksheetArchive(data)
        let manifest = try WorksheetXML.read(archive.member("xl/workbook.xml"), kind: .workbook)
        let relations = try WorksheetXML.read(archive.member("xl/_rels/workbook.xml.rels"), kind: .relations)
        guard let id = manifest.sheetID, var path = relations.relationships[id] else { throw EvidenceFailure("Workbook has no first worksheet.") }
        if path.hasPrefix("/") { path.removeFirst() } else { path = "xl/" + path }
        let shared = archive.entries["xl/sharedStrings.xml"] == nil ? [] :
            try WorksheetXML.read(archive.member("xl/sharedStrings.xml"), kind: .strings).strings
        let sheet = try WorksheetXML.read(archive.member(path), kind: .sheet, shared: shared)
        return try sheet.table.result(parser: "XLSX first worksheet")
    }
}

private struct EvidenceTable {
    var columns: [String] = []
    var rows: [[String]] = []
    var count = 0

    /// Records source shape and bounded previews, skipping empty worksheet rows.
    mutating func accept(_ row: [String]) throws {
        guard !row.isEmpty else { return }
        if columns.isEmpty {
            columns = row.map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
            guard columns.contains(where: { !$0.isEmpty }) else { throw EvidenceFailure("The header row is empty.") }
        } else {
            count += 1
            if rows.count < IntakeBounds.previewRows { rows.append(row) }
        }
    }

    /// Generates metadata exclusively from the parsed table.
    func result(parser: String) throws -> EvidenceRead {
        guard !columns.isEmpty else { throw EvidenceFailure("No header row found.") }
        return EvidenceRead(outcome: count == 0 ? .empty : .extracted,
                            summary: "\(count.formatted()) rows · \(columns.count) columns", parser: parser,
                            fields: [.init(label: "Rows", value: String(count)), .init(label: "Columns", value: String(columns.count))],
                            columns: columns, preview: rows, rows: count)
    }
}

private struct WorksheetArchive {
    struct Entry { let method, size, expanded, offset: Int; let crc: UInt32 }
    let data: Data
    var entries: [String: Entry] = [:]

    /// Scans the central directory without trusting paths as filesystem locations.
    init(_ data: Data) throws {
        self.data = data
        let invalid = EvidenceFailure("Invalid or unsupported XLSX archive.")
        guard data.count >= 22 else { throw invalid }
        guard let end = stride(from: data.count - 22, through: max(0, data.count - 65557), by: -1).first(where: {
            Self.word(data, $0, 4) == 0x06054b50 && $0 + 22 + Self.word(data, $0+20, 2) == data.count
        }) else { throw invalid }
        let count = Self.word(data, end + 10, 2)
        var cursor = Self.word(data, end + 16, 4)
        guard count <= 4096 else { throw invalid }
        for _ in 0..<count {
            guard cursor >= 0, cursor + 46 <= end, Self.word(data, cursor, 4) == 0x02014b50 else { throw invalid }
            let size = Self.word(data, cursor+28, 2)
            let nameStart = cursor + 46
            let nameEnd = nameStart + size
            guard nameEnd <= end, let name = String(data: data.subdata(in: nameStart..<nameEnd), encoding: .utf8) else { throw invalid }
            entries[name] = Entry(method: Self.word(data,cursor+10,2), size: Self.word(data,cursor+20,4),
                                  expanded: Self.word(data,cursor+24,4), offset: Self.word(data,cursor+42,4),
                                  crc: UInt32(Self.word(data,cursor+16,4)))
            cursor = nameEnd + Self.word(data,cursor+30,2) + Self.word(data,cursor+32,2)
        }
    }

    /// Reads a little-endian ZIP header field after the caller checks header bounds.
    static func word(_ data: Data, _ offset: Int, _ bytes: Int) -> Int {
        (0..<bytes).reduce(0) { $0 | Int(data[offset+$1]) << (8 * $1) }
    }

    /// Reads one member from the in-memory archive and checks its declared uncompressed size.
    func member(_ name: String) throws -> Data {
        let failure = EvidenceFailure("Missing or damaged worksheet data.")
        guard let e = entries[name], e.expanded <= 48 * 1024 * 1024, e.offset + 30 <= data.count,
              Self.word(data,e.offset,4) == 0x04034b50 else { throw failure }
        let start = e.offset + 30 + Self.word(data,e.offset+26,2) + Self.word(data,e.offset+28,2)
        guard start + e.size <= data.count else { throw failure }
        let bytes = data.subdata(in: start..<start+e.size)
        let result: Data
        switch e.method {
        case 0: result = bytes
        case 8: result = try EvidenceTableReader.inflateBytes(bytes, gzip: false, limit: e.expanded)
        default: throw failure
        }
        let checksum = result.withUnsafeBytes { crc32(0, $0.bindMemory(to: Bytef.self).baseAddress, uInt($0.count)) }
        guard result.count == e.expanded, checksum == e.crc else { throw failure }
        return result
    }
}

private final class WorksheetXML: NSObject, XMLParserDelegate {
    enum Kind { case workbook, relations, strings, sheet }
    let kind: Kind
    let shared: [String]
    var strings: [String] = []
    var relationships: [String:String] = [:]
    var sheetID: String?
    var table = EvidenceTable()
    var value = "", type = "", parts = "", column = 0
    var collecting = false
    var row: [String] = []
    var problem: Error?

    /// Selects the worksheet XML part and its shared-string table.
    init(_ kind: Kind, _ shared: [String]) { self.kind = kind; self.shared = shared }

    /// Parses internal OOXML only; ignores external relationships and rejects entity declarations.
    static func read(_ data: Data, kind: Kind, shared: [String] = []) throws -> WorksheetXML {
        guard !data.contains(0), data.range(of: Data("<!DOCTYPE".utf8)) == nil,
              data.range(of: Data("<!ENTITY".utf8)) == nil else { throw EvidenceFailure("Unsupported worksheet XML declaration.") }
        let delegate = WorksheetXML(kind, shared)
        let parser = XMLParser(data: data)
        parser.shouldResolveExternalEntities = false
        parser.delegate = delegate
        guard parser.parse() && delegate.problem == nil else { throw delegate.problem ?? EvidenceFailure("Invalid worksheet XML.") }
        return delegate
    }

    /// Finds the first sheet and handles sparse cells by their A1 column references.
    func parser(_ parser: XMLParser, didStartElement elementName: String, namespaceURI: String?, qualifiedName: String?, attributes a: [String:String]) {
        let el = elementName.components(separatedBy: ":").last ?? elementName
        switch (kind,el) {
        case (.workbook,"sheet"): if sheetID == nil { sheetID = a["r:id"] }
        case (.relations,"Relationship"):
            if a["TargetMode"] != "External", let id = a["Id"], let target = a["Target"] { relationships[id] = target }
        case (.strings,"si"), (.sheet,"is"): parts = ""
        case (.strings,"t"), (.sheet,"t"), (.sheet,"v"): collecting = true; value = ""
        case (.sheet,"row"): row = []
        case (.sheet,"c"):
            type = a["t"] ?? ""; value = ""; parts = ""
            column = row.count
            if let ref = a["r"] {
                let letters = ref.utf8.prefix { (65...90).contains($0) }
                guard !letters.isEmpty, letters.count <= 3 else { problem = EvidenceFailure("Invalid worksheet cell reference."); parser.abortParsing(); return }
                column = letters.reduce(0) { $0 * 26 + Int($1 - 64) } - 1
            }
            if column >= IntakeBounds.maxColumns { problem = EvidenceFailure("Worksheet exceeds 256 columns."); parser.abortParsing() }
        default: break
        }
    }

    /// Accumulates text inside value and rich-text runs, with a per-cell cap.
    func parser(_ parser: XMLParser, foundCharacters string: String) {
        if collecting {
            value += string
            if value.utf8.count > IntakeBounds.cellBytes { problem = EvidenceFailure("Worksheet cell is too large."); parser.abortParsing() }
        }
    }

    /// Resolves shared-string references and commits the completed row.
    func parser(_ parser: XMLParser, didEndElement elementName: String, namespaceURI: String?, qualifiedName: String?) {
        let el = elementName.components(separatedBy: ":").last ?? elementName
        switch (kind,el) {
        case (.sheet,"v"): collecting = false
        case (.strings,"t"), (.sheet,"t"): collecting = false; parts = String((parts + value).prefix(768))
        case (.strings,"si"): strings.append(parts)
        case (.sheet,"c"):
            guard column < IntakeBounds.maxColumns else { return }
            let decoded: String
            if type == "s" {
                guard let i = Int(value), shared.indices.contains(i) else { problem = EvidenceFailure("Missing shared worksheet string."); parser.abortParsing(); return }
                decoded = shared[i]
            } else { decoded = type == "inlineStr" ? parts : value }
            while row.count <= column { row.append("") }
            row[column] = String(decoded.prefix(768))
        case (.sheet,"row"):
            do { try Task.checkCancellation(); try table.accept(row) } catch { problem = error; parser.abortParsing() }
        default: break
        }
    }
}
