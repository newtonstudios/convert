import AppKit
import Foundation

/// Pages documents (.pages): their text, read straight from the file. Pages isn't needed.
///
/// A .pages file is a zip archive. The document is in its `Index/*.iwa` files, a format Apple
/// hasn't published: Snappy-compressed chunks holding a list of Protocol Buffers messages. Convert
/// reads only what it needs from it, the text and which paragraphs are headings, and steps over
/// everything else. So what comes out is text only: no pictures, tables, fonts or page layout.
enum Pages {
    struct Paragraph: Equatable {
        var text: String
        /// 0 for body text, 1 for a title or top heading, 2 and 3 for the headings below it.
        var level = 0
    }

    static func isPages(_ url: URL) -> Bool { url.pathExtension.lowercased() == "pages" }

    static let unreadable = ConvertError("Couldn't read this Pages document")
    /// No real document's text and styles come near this; a file that claims more is refused.
    static let maximumUnpacked = 256 << 20

    // MARK: Reading

    /// The document's paragraphs: the body first, then text boxes and footnotes.
    static func paragraphs(of url: URL) throws -> [Paragraph] {
        let paragraphs = try paragraphs(inIndex: try index(of: url))
        guard paragraphs.contains(where: { !$0.text.isEmpty }) else {
            throw ConvertError("This Pages document has no text Convert can read")
        }
        return paragraphs
    }

    /// Every `.iwa` file of the document, unpacked and joined. A document is one zip file, or a
    /// folder (a "package") with the same files in an `Index.zip` inside it.
    private static func index(of url: URL) throws -> [UInt8] {
        var isFolder: ObjCBool = false
        FileManager.default.fileExists(atPath: url.path, isDirectory: &isFolder)
        let archive = isFolder.boolValue ? url.appendingPathComponent("Index.zip") : url
        // unzip writes the files one after the other. An .iwa file is a row of chunks, so several
        // of them in a row still are.
        let packed = try unzip(archive, "Index/*.iwa")
        guard !packed.isEmpty else {
            throw ConvertError(
                "Convert can't read this Pages document. It may be from Pages ’09 or earlier: "
                    + "open it in Pages and save it again, or export it from there")
        }
        // Chunks start with a zero byte. A document with a password is encrypted and doesn't.
        guard packed[0] == 0 else { throw ConvertError("This Pages document is protected with a password") }
        return try IWA.unpack(packed, limit: maximumUnpacked)
    }

    private static func unzip(_ archive: URL, _ pattern: String) throws -> [UInt8] {
        // unzip reads [ ] * and ? in an archive's name as a pattern, and "report [1].pages" is a
        // perfectly good name. So it gets the archive under a plain name: a link in a temp folder.
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
        let link = dir.appendingPathComponent("document.zip")
        defer { try? FileManager.default.removeItem(at: dir) }
        do {
            try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
            try FileManager.default.createSymbolicLink(at: link, withDestinationURL: archive.absoluteURL)
        } catch { throw unreadable }
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/unzip")
        p.arguments = ["-p", link.path, pattern]
        let out = Pipe()
        p.standardOutput = out
        p.standardError = FileHandle.nullDevice
        p.standardInput = FileHandle.nullDevice
        do { try p.run() } catch { throw unreadable }
        var data = Data()
        while let chunk = try? out.fileHandleForReading.read(upToCount: 1 << 20), !chunk.isEmpty {
            data.append(chunk)
            if data.count > maximumUnpacked {
                p.terminate()
                throw ConvertError("This Pages document is too big to convert")
            }
        }
        p.waitUntilExit()
        // 11: nothing in the archive matched. Anything else that isn't success: not a zip archive.
        guard p.terminationStatus == 0 || p.terminationStatus == 11 else { throw unreadable }
        return [UInt8](data)
    }

    /// Finds the text in the unpacked index: the messages that hold text ("storages"), and the
    /// paragraph styles that say which of their paragraphs are headings.
    static func paragraphs(inIndex index: [UInt8]) throws -> [Paragraph] {
        var storages: [(kind: Int, text: String, styles: [(start: Int, style: Int)])] = []
        var styles: [Int: (name: String, parent: Int?)] = [:]
        try IWA.messages(in: index) { id, type, message in
            switch type {
            case 2001, 2005:  // TSWP.StorageArchive
                var kind = 0
                var text = ""
                var runs: [(Int, Int)] = []
                try message.fields { number, value in
                    switch (number, value) {
                    case (1, .number(let n)): kind = n
                    case (3, .bytes(let part)): text += String(decoding: part.bytes, as: UTF8.self)
                    case (5, .bytes(let table)):  // Paragraph styles: from which character each one applies.
                        try table.fields { number, value in
                            guard number == 1, case .bytes(let entry) = value else { return }
                            var start = 0
                            var style = 0
                            try entry.fields { number, value in
                                if number == 1, case .number(let n) = value { start = n }
                                if number == 2, case .bytes(let reference) = value {
                                    style = try reference.firstNumber(1) ?? 0
                                }
                            }
                            runs.append((start, style))
                        }
                    default: break
                    }
                }
                storages.append((kind, text, runs))
            case 2022:  // TSWP.ParagraphStyleArchive: field 1 is the style's name, identifier and parent.
                guard let base = try message.firstBytes(1) else { return }
                let identifier = try base.firstBytes(2).map { String(decoding: $0.bytes, as: UTF8.self) }
                let name = try base.firstBytes(1).map { String(decoding: $0.bytes, as: UTF8.self) }
                // The identifier is the same in every language; the name is what the user sees.
                styles[id] = (identifier ?? name ?? "", try base.firstBytes(3)?.firstNumber(1))
            default: break
            }
        }

        /// A style changed by hand ("Heading, but blue") has no name of its own: its parent's counts.
        func level(ofStyle id: Int) -> Int {
            var id: Int? = id
            for _ in 0..<8 {
                guard let current = id, let style = styles[current] else { return 0 }
                if !style.name.isEmpty { return headingLevel(style.name) }
                id = style.parent
            }
            return 0
        }

        // Kinds: 0 body, 1 header or footer, 2 footnote, 3 text box, 4 note, 5 table cell.
        // A header or footer would repeat on every page, and tables aren't carried over.
        var paragraphs: [Paragraph] = []
        for kind in [0, 3, 2] {
            for storage in storages where storage.kind == kind {
                paragraphs += split(storage.text, styles: storage.styles.map { ($0.start, level(ofStyle: $0.style)) })
            }
        }
        return paragraphs
    }

    /// "Title", "Heading 1", "Heading 2" … at the end of a style's identifier (or as its name).
    static func headingLevel(_ style: String) -> Int {
        let name = style.components(separatedBy: "paragraphstyle-").last ?? style
        if name == "Title" || name == "Heading" { return 1 }
        guard name.hasPrefix("Heading "), let n = Int(name.dropFirst("Heading ".count)), n >= 1 else { return 0 }
        return min(n, 3)
    }

    /// Cuts a storage's text into paragraphs. `styles` says from which character (counted the way
    /// Pages does, in UTF-16) each heading level applies.
    static func split(_ text: String, styles: [(start: Int, level: Int)]) -> [Paragraph] {
        var paragraphs: [Paragraph] = []
        var current: [unichar] = []
        var start = 0
        let units = Array(text.utf16)
        func end(at position: Int) {
            let level = styles.last { $0.start <= start }?.level ?? 0
            let line = String(utf16CodeUnits: current, count: current.count).trimmingCharacters(in: .whitespaces)
            paragraphs.append(Paragraph(text: line, level: line.isEmpty ? 0 : level))
            current = []
            start = position + 1
        }
        for (i, unit) in units.enumerated() {
            switch unit {
            case 0x0A, 0x0D, 0x2029, 0x04, 0x05, 0x0C: end(at: i)  // paragraph, section, page and column breaks
            case 0x0B, 0x2028: current.append(0x20)  // a line break inside a paragraph
            case 0xFFFC, 0x0E, 0xFEFF: break  // where a picture, table or footnote mark sits
            default: current.append(unit)
            }
        }
        if !current.isEmpty { end(at: units.count) }
        // Not more than one empty paragraph in a row, and none at either end.
        var tidy: [Paragraph] = []
        for p in paragraphs where !(p.text.isEmpty && (tidy.last?.text.isEmpty ?? true)) { tidy.append(p) }
        if tidy.last?.text.isEmpty == true { tidy.removeLast() }
        return tidy
    }

    // MARK: Writing

    /// The paragraphs as styled text: headings bigger and bold, so every format that keeps
    /// headings (Word, Markdown, HTML, PDF) shows them.
    static func styledText(_ paragraphs: [Paragraph]) -> NSAttributedString {
        let sizes: [CGFloat] = [12, 24, 18, 14]
        let text = NSMutableAttributedString()
        for paragraph in paragraphs {
            let size = sizes[min(paragraph.level, sizes.count - 1)]
            let spacing = NSMutableParagraphStyle()
            spacing.paragraphSpacing = paragraph.level > 0 ? 8 : 6
            if paragraph.level > 0 { spacing.paragraphSpacingBefore = 10 }
            text.append(
                NSAttributedString(
                    string: paragraph.text + "\n",
                    attributes: [
                        .font: paragraph.level > 0
                            ? NSFont.boldSystemFont(ofSize: size) : NSFont.systemFont(ofSize: size),
                        .paragraphStyle: spacing,
                    ]))
        }
        return text
    }

    /// The paragraphs as Markdown. Which ones are headings is known here, so they're written as
    /// such; styled text from other formats has only bigger letters to go by.
    static func markdown(_ paragraphs: [Paragraph]) -> String {
        let blocks = paragraphs.filter { !$0.text.isEmpty }.map { paragraph in
            let text = MarkdownWriter.escaped(paragraph.text)
            return paragraph.level > 0
                ? String(repeating: "#", count: paragraph.level) + " " + text : MarkdownWriter.lineStartsEscaped(text)
        }
        return blocks.isEmpty ? "" : blocks.joined(separator: "\n\n") + "\n"
    }

    /// The document as a Rich Text file in a temp folder of its own, which every other document
    /// conversion can start from. The caller removes the folder.
    static func renderToTempRTF(_ url: URL) throws -> URL {
        let text = styledText(try paragraphs(of: url))
        let rtf = try text.data(
            from: NSRange(location: 0, length: text.length),
            documentAttributes: [.documentType: NSAttributedString.DocumentType.rtf])
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        let out = dir.appendingPathComponent("document.rtf")
        try rtf.write(to: out)
        return out
    }
}

// MARK: - The .iwa format

/// Just enough of Apple's .iwa format to walk its messages.
enum IWA {
    /// A stretch of the unpacked index: one message, or one field inside a message.
    struct Slice {
        let source: [UInt8]
        let range: Range<Int>
        var bytes: ArraySlice<UInt8> { source[range] }
    }

    enum Value {
        case number(Int)
        case bytes(Slice)
    }

    /// Unpacks an .iwa file: chunks of a zero byte, a three-byte length and that many bytes of
    /// Snappy-compressed data.
    static func unpack(_ packed: [UInt8], limit: Int) throws -> [UInt8] {
        var out: [UInt8] = []
        var i = 0
        while i < packed.count {
            guard packed[i] == 0, i + 4 <= packed.count else { throw Pages.unreadable }
            let length = Int(packed[i + 1]) | Int(packed[i + 2]) << 8 | Int(packed[i + 3]) << 16
            i += 4
            guard i + length <= packed.count else { throw Pages.unreadable }
            try unsnappy(packed, i..<i + length, into: &out, limit: limit)
            i += length
        }
        return out
    }

    /// Snappy: the unpacked length, then pieces that are either new bytes or "the same as that
    /// many bytes, this far back".
    private static func unsnappy(_ b: [UInt8], _ range: Range<Int>, into out: inout [UInt8], limit: Int) throws {
        var i = range.lowerBound
        let end = range.upperBound
        func need(_ n: Int) throws {
            guard i + n <= end else { throw Pages.unreadable }
        }
        func little(_ n: Int) throws -> Int {
            try need(n)
            defer { i += n }
            return (0..<n).reduce(0) { $0 | Int(b[i + $1]) << (8 * $1) }
        }
        let start = out.count
        let expected = try varint(b, &i, end)
        guard expected <= limit - start else { throw ConvertError("This Pages document is too big to convert") }
        while i < end {
            let tag = Int(b[i])
            i += 1
            var length = tag >> 2
            if tag & 3 == 0 {
                if length >= 60 { length = try little(length - 59) }
                length += 1
                try need(length)
                guard out.count - start + length <= expected else { throw Pages.unreadable }
                out += b[i..<i + length]
                i += length
                continue
            }
            let offset: Int
            switch tag & 3 {
            case 1:
                length = (tag >> 2 & 7) + 4
                offset = (tag >> 5) << 8 | (try little(1))
            case 2:
                length += 1
                offset = try little(2)
            default:
                length += 1
                offset = try little(4)
            }
            guard offset > 0, offset <= out.count - start, out.count - start + length <= expected else {
                throw Pages.unreadable
            }
            // One byte at a time: the copy may run into the bytes it is writing (that's how runs are stored).
            for _ in 0..<length { out.append(out[out.count - offset]) }
        }
        guard out.count - start == expected else { throw Pages.unreadable }
    }

    static func varint(_ b: [UInt8], _ i: inout Int, _ end: Int) throws -> Int {
        var value: UInt64 = 0
        var shift: UInt64 = 0
        while true {
            guard i < end, shift < 64 else { throw Pages.unreadable }
            let byte = b[i]
            i += 1
            value |= UInt64(byte & 0x7F) << shift
            if byte & 0x80 == 0 { return Int(truncatingIfNeeded: value) }
            shift += 7
        }
    }

    /// Calls `body` for every message in the index, with the id of the object it belongs to and
    /// its type. The index is a row of objects: a length, a header that lists the object's
    /// messages (type and length each), then those messages.
    static func messages(in index: [UInt8], _ body: (_ id: Int, _ type: Int, _ message: Slice) throws -> Void) throws {
        var i = 0
        while i < index.count {
            let headerLength = try varint(index, &i, index.count)
            guard headerLength >= 0, i + headerLength <= index.count else { throw Pages.unreadable }
            let header = Slice(source: index, range: i..<i + headerLength)
            i += headerLength
            var id = 0
            var listed: [(type: Int, length: Int)] = []
            try header.fields { number, value in
                if number == 1, case .number(let n) = value { id = n }
                if number == 2, case .bytes(let info) = value {
                    listed.append((try info.firstNumber(1) ?? 0, try info.firstNumber(3) ?? 0))
                }
            }
            for message in listed {
                guard message.length >= 0, i + message.length <= index.count else { throw Pages.unreadable }
                try body(id, message.type, Slice(source: index, range: i..<i + message.length))
                i += message.length
            }
        }
    }
}

extension IWA.Slice {
    /// Calls `body` for each field of a Protocol Buffers message: its number, and a number or bytes.
    func fields(_ body: (_ number: Int, _ value: IWA.Value) throws -> Void) throws {
        var i = range.lowerBound
        let end = range.upperBound
        while i < end {
            let key = try IWA.varint(source, &i, end)
            switch key & 7 {
            case 0: try body(key >> 3, .number(try IWA.varint(source, &i, end)))
            case 1: i += 8
            case 5: i += 4
            case 2:
                let length = try IWA.varint(source, &i, end)
                guard length >= 0, i + length <= end else { throw Pages.unreadable }
                try body(key >> 3, .bytes(IWA.Slice(source: source, range: i..<i + length)))
                i += length
            default: throw Pages.unreadable
            }
            guard i <= end else { throw Pages.unreadable }
        }
    }

    func firstNumber(_ wanted: Int) throws -> Int? {
        var found: Int?
        try fields { number, value in
            if number == wanted, found == nil, case .number(let n) = value { found = n }
        }
        return found
    }

    func firstBytes(_ wanted: Int) throws -> IWA.Slice? {
        var found: IWA.Slice?
        try fields { number, value in
            if number == wanted, found == nil, case .bytes(let slice) = value { found = slice }
        }
        return found
    }
}
