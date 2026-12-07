import Foundation
import Testing

@testable import Convert

/// Pages documents: the text and its headings, read from the file itself.
final class PagesTests {
    private let dir: URL

    init() throws {
        dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: false)
    }

    deinit {
        try? FileManager.default.removeItem(at: dir)
    }

    /// A document written by Pages itself (version 15.1), with only its two index files kept.
    private var sample: URL {
        URL(fileURLWithPath: #filePath)  // Tests/ConvertTests/PagesTests.swift
            .deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("Fixtures/sample.pages")
    }

    // MARK: Building an index by hand

    private func varint(_ n: Int) -> [UInt8] {
        var n = UInt64(n)
        var bytes: [UInt8] = []
        repeat {
            bytes.append(UInt8(n & 0x7F) | (n > 0x7F ? 0x80 : 0))
            n >>= 7
        } while n > 0
        return bytes
    }

    private func field(_ number: Int, _ value: Int) -> [UInt8] { varint(number << 3) + varint(value) }
    private func field(_ number: Int, _ bytes: [UInt8]) -> [UInt8] {
        varint(number << 3 | 2) + varint(bytes.count) + bytes
    }
    private func field(_ number: Int, _ text: String) -> [UInt8] { field(number, Array(text.utf8)) }

    /// One object with one message, the way the index lists it.
    private func object(_ id: Int, type: Int, _ message: [UInt8]) -> [UInt8] {
        let header = field(1, id) + field(2, field(1, type) + field(3, message.count))
        return varint(header.count) + header + message
    }

    private func storage(_ id: Int, kind: Int, _ text: String, styles: [(start: Int, style: Int)] = []) -> [UInt8] {
        let table = styles.flatMap { field(1, field(1, $0.start) + field(2, field(1, $0.style))) }
        return object(id, type: 2001, field(1, kind) + field(3, text) + field(5, table))
    }

    private func style(_ id: Int, name: String? = nil, identifier: String? = nil, parent: Int? = nil) -> [UInt8] {
        var base: [UInt8] = []
        if let name { base += field(1, name) }
        if let identifier { base += field(2, identifier) }
        if let parent { base += field(3, field(1, parent)) }
        return object(id, type: 2022, field(1, base))
    }

    /// The index as an .iwa file: Snappy chunks that hold their bytes as they are.
    private func packed(_ index: [UInt8]) -> [UInt8] {
        var out: [UInt8] = []
        for start in stride(from: 0, to: index.count, by: 60_000) {
            let part = Array(index[start..<min(start + 60_000, index.count)])
            // A literal with a two-byte length.
            let chunk =
                varint(part.count) + [61 << 2, UInt8((part.count - 1) & 0xFF), UInt8((part.count - 1) >> 8)] + part
            out += [0, UInt8(chunk.count & 0xFF), UInt8(chunk.count >> 8 & 0xFF), UInt8(chunk.count >> 16)] + chunk
        }
        return out
    }

    /// A .pages file holding the given files.
    private func document(_ name: String = "report.pages", files: [String: [UInt8]]) throws -> URL {
        let folder = dir.appendingPathComponent(UUID().uuidString)
        for (path, bytes) in files {
            let file = folder.appendingPathComponent(path)
            try FileManager.default.createDirectory(
                at: file.deletingLastPathComponent(), withIntermediateDirectories: true)
            try Data(bytes).write(to: file)
        }
        let out = dir.appendingPathComponent(name)
        let zip = Process()
        zip.executableURL = URL(fileURLWithPath: "/usr/bin/zip")
        zip.currentDirectoryURL = folder
        zip.arguments = ["-q", "-r", out.path, "."]
        try zip.run()
        zip.waitUntilExit()
        try #require(zip.terminationStatus == 0)
        try FileManager.default.removeItem(at: folder)
        return out
    }

    /// A report with a title, two levels of headings and a heading somebody recoloured.
    private var report: [UInt8] {
        let text = "Annual report\nSummary\nWe grew.\nNumbers\nRevenue\nIt went up.\n"
        return style(1, name: "Titel", identifier: "text-0-paragraphstyle-Title")
            + style(2, name: "Überschrift", identifier: "text-11-paragraphstyle-Heading 1")
            + style(3, name: "Heading 2", identifier: "text-12-paragraphstyle-Heading 2")
            + style(4, name: "Body", identifier: "text-20-paragraphstyle-Body 1")
            + style(5, parent: 2)  // "Heading", changed by hand
            + storage(
                10, kind: 0, text,
                styles: [(0, 1), (14, 2), (22, 4), (31, 5), (39, 3), (47, 4)])
    }

    // MARK: A real document

    @Test func aDocumentWrittenByPagesGivesItsParagraphs() throws {
        #expect(
            try Pages.paragraphs(of: sample) == [
                Pages.Paragraph(text: "Convert sample"),
                Pages.Paragraph(
                    text: "This document was written in Pages. It has a heading, a paragraph with some bold words, "
                        + "and a second paragraph."),
                Pages.Paragraph(text: "Grüße aus Zürich: äöü, “quotes”, and an emoji-free last line."),
            ])
    }

    @Test func itConvertsToEveryDocumentFormat() throws {
        let input = dir.appendingPathComponent("letter [1].pages")  // unzip would read [1] as a pattern
        try FileManager.default.copyItem(at: sample, to: input)
        let offered = Targets.groups(for: [try #require(MediaKind.of(input))]).flatMap(\.1).map(\.id)
        #expect(offered == ["pdf-doc", "docx", "doc", "odt", "rtf", "txt", "html", "md"])

        let text = try DocConv.textutil(input, try #require(Targets.byID("txt")), runner: Runner())
        #expect(text.lastPathComponent == "letter [1].txt")
        #expect(try String(contentsOf: text, encoding: .utf8).contains("Grüße aus Zürich: äöü, “quotes”"))

        // Read back with textutil, in a process of its own: reading a document in this one would
        // take the main thread, which another test is timing.
        for id in ["docx", "odt", "rtf", "html", "doc"] {
            let out = try DocConv.textutil(input, try #require(Targets.byID(id)), runner: Runner())
            let back = try runSync("/usr/bin/textutil", ["-convert", "txt", "-stdout", out.path])
            #expect(back.contains("This document was written in Pages."), "\(id)")
        }
    }

    // MARK: Headings and order

    @Test func headingsComeFromTheParagraphStyles() throws {
        let paragraphs = try Pages.paragraphs(inIndex: report)
        #expect(
            paragraphs == [
                Pages.Paragraph(text: "Annual report", level: 1),
                Pages.Paragraph(text: "Summary", level: 1),
                Pages.Paragraph(text: "We grew."),
                Pages.Paragraph(text: "Numbers", level: 1),  // the recoloured heading is still a heading
                Pages.Paragraph(text: "Revenue", level: 2),
                Pages.Paragraph(text: "It went up."),
            ])
    }

    @Test func headingLevelsGoByTheStyleIdentifier() {
        #expect(Pages.headingLevel("text-0-paragraphstyle-Title") == 1)
        #expect(Pages.headingLevel("text-11-paragraphstyle-Heading 1") == 1)
        #expect(Pages.headingLevel("text-12-paragraphstyle-Heading 2") == 2)
        #expect(Pages.headingLevel("text-14-paragraphstyle-Heading 4") == 3)
        #expect(Pages.headingLevel("Heading") == 1)  // a style with only a name
        #expect(Pages.headingLevel("text-20-paragraphstyle-Body 1") == 0)
        #expect(Pages.headingLevel("text-6-paragraphstyle-Subtitle") == 0)
        #expect(Pages.headingLevel("Heading Red") == 0)
        #expect(Pages.headingLevel("") == 0)
    }

    @Test func markdownKeepsTheHeadings() throws {
        let input = try document(files: ["Index/Document.iwa": packed(report)])
        let out = try DocConv.markdown(input, runner: Runner())
        let markdown = try String(contentsOf: out, encoding: .utf8)
        #expect(
            markdown == """
                # Annual report

                # Summary

                We grew.

                # Numbers

                ## Revenue

                It went up.

                """)
        // What would be Markdown syntax in the text is escaped.
        let tricky = [
            Pages.Paragraph(text: "1. *Not* a list", level: 0), Pages.Paragraph(text: "Costs & <b>", level: 2),
        ]
        #expect(Pages.markdown(tricky) == "1\\. \\*Not\\* a list\n\n## Costs & \\<b>\n")
    }

    @Test func textBoxesAndFootnotesFollowTheBodyAndHeadersAreLeftOut() throws {
        let index =
            storage(1, kind: 3, "In a box")
            + storage(2, kind: 1, "Page header")
            + storage(3, kind: 2, "A footnote")
            + storage(4, kind: 5, "A table cell")
            + storage(5, kind: 0, "The body")
        #expect(try Pages.paragraphs(inIndex: index).map(\.text) == ["The body", "In a box", "A footnote"])
    }

    @Test func everyIndexFileIsRead() throws {
        // A long document is spread over several files.
        let input = try document(files: [
            "Index/Document.iwa": packed(storage(1, kind: 0, "First part", styles: [(0, 7)])),
            "Index/Document-2.iwa": packed(storage(2, kind: 3, "Second part")),
            "Index/DocumentStylesheet.iwa": packed(style(7, identifier: "text-0-paragraphstyle-Title")),
            "preview.jpg": [0xFF, 0xD8, 0xFF],
        ])
        #expect(
            try Pages.paragraphs(of: input) == [
                Pages.Paragraph(text: "First part", level: 1), Pages.Paragraph(text: "Second part"),
            ])
    }

    // MARK: Paragraphs

    @Test func textIsCutIntoParagraphs() {
        let cut = Pages.split("One\nTwo\rThree\u{2029}Four", styles: [])
        #expect(cut.map(\.text) == ["One", "Two", "Three", "Four"])
        // A line break stays inside its paragraph; a picture's place leaves nothing behind.
        #expect(Pages.split("Dear all,\u{2028}hello\u{FFFC}\n", styles: []).map(\.text) == ["Dear all, hello"])
        // Page and section breaks end a paragraph too.
        #expect(Pages.split("End of one\u{05}Start of two", styles: []).map(\.text) == ["End of one", "Start of two"])
        // One empty line between paragraphs at most, none at the ends.
        #expect(Pages.split("\n\nOne\n\n\n\nTwo\n\n", styles: []).map(\.text) == ["One", "", "Two"])
        #expect(Pages.split("", styles: []).isEmpty)
    }

    @Test func stylePositionsCountTheWayPagesDoes() {
        // An emoji is two units in UTF-16, which is what Pages counts in.
        let cut = Pages.split("Hi 👋\nHeading\nBody", styles: [(0, 0), (6, 2), (14, 0)])
        #expect(
            cut == [
                Pages.Paragraph(text: "Hi 👋"), Pages.Paragraph(text: "Heading", level: 2),
                Pages.Paragraph(text: "Body"),
            ])
        // An empty paragraph is never a heading.
        #expect(Pages.split("\nText", styles: [(0, 1), (1, 0)]).allSatisfy { $0.level == 0 })
    }

    // MARK: Unpacking

    @Test func snappyRepeatsAreUnpacked() throws {
        // Ten times "a": one "a", then "nine more of what's one back".
        #expect(
            try IWA.unpack([0, 5, 0, 0, 0x0A, 0x00, 0x61, 0x15, 0x01], limit: 100)
                == [UInt8](repeating: 0x61, count: 10))
        // "abababab": "ab", then "six more of what's two back", which runs into what it writes.
        #expect(
            try IWA.unpack([0, 6, 0, 0, 0x08, 0x04, 0x61, 0x62, 0x09, 0x02], limit: 100) == Array("abababab".utf8))
        // Two chunks in a row, as when several files are read one after the other.
        let twice: [UInt8] = [0, 3, 0, 0, 0x01, 0x00, 0x78, 0, 3, 0, 0, 0x01, 0x00, 0x79]
        #expect(try IWA.unpack(twice, limit: 100) == Array("xy".utf8))
        // The real document survives the trip through a hand-made index as well.
        #expect(try Pages.paragraphs(inIndex: IWA.unpack(packed(report), limit: 1 << 20)).count == 6)
    }

    @Test func damagedDataFailsCleanly() {
        let damaged: [[UInt8]] = [
            [0, 5, 0, 0, 0x0A, 0x00, 0x61, 0x15],  // cut off
            [0, 9, 0, 0, 0x0A, 0x00, 0x61, 0x15, 0x01],  // a chunk longer than the file
            [0, 5, 0, 0, 0x0A, 0x00, 0x61, 0x15, 0x05],  // "the same as five back", with one byte written
            [0, 5, 0, 0, 0x0A, 0x00, 0x61, 0x15, 0x00],  // "zero back"
            [0, 5, 0, 0, 0x03, 0x00, 0x61, 0x15, 0x01],  // unpacks to more than it says
            [0, 3, 0, 0, 0x05, 0x00, 0x61],  // … and to less
            [1, 3, 0, 0, 0x01, 0x00, 0x61],  // not a chunk
            [0, 3, 0],  // no room for a length
        ]
        for bytes in damaged {
            #expect(throws: ConvertError.self, "\(bytes)") { try IWA.unpack(bytes, limit: 100) }
        }
        // A file that claims to unpack to more than is allowed is refused before anything is unpacked.
        #expect(throws: ConvertError.self) { try IWA.unpack([0, 5, 0, 0, 0x0A, 0x00, 0x61, 0x15, 0x01], limit: 9) }

        let brokenIndexes: [[UInt8]] = [
            [0x05, 0x08],  // a header longer than the index
            varint(4) + field(2, field(1, 2001) + field(3, 50)),  // a message longer than the index
            object(1, type: 2001, [0x0B]),  // a kind of field that doesn't exist any more
            object(1, type: 2001, [0x1A, 0x7F, 0x41]),  // text longer than its message
            object(1, type: 2001, [0x08]),  // a number that never ends
        ]
        for index in brokenIndexes {
            #expect(throws: ConvertError.self, "\(index)") { try Pages.paragraphs(inIndex: index) }
        }
    }

    // MARK: Documents Convert can't read

    @Test func unreadableDocumentsSayWhy() throws {
        // A password: the index is encrypted, so it doesn't start like one.
        let locked = try document("locked.pages", files: ["Index/Document.iwa": [0x8F, 0x12, 0x77, 0x01]])
        var error = #expect(throws: ConvertError.self) { try Pages.paragraphs(of: locked) }
        #expect(error?.message.contains("password") == true)

        // Pages ’09 and earlier kept the document as XML.
        let old = try document("old.pages", files: ["index.xml": Array("<sl:document/>".utf8)])
        error = #expect(throws: ConvertError.self) { try Pages.paragraphs(of: old) }
        #expect(error?.message.contains("’09") == true)

        // Not a Pages document at all.
        let fake = dir.appendingPathComponent("fake.pages")
        try Data("just some text".utf8).write(to: fake)
        error = #expect(throws: ConvertError.self) { try Pages.paragraphs(of: fake) }
        #expect(error?.message == "Couldn't read this Pages document")

        // Only pictures and tables: nothing to take.
        let empty = try document("empty.pages", files: ["Index/Document.iwa": packed(storage(1, kind: 5, "Cell"))])
        error = #expect(throws: ConvertError.self) { try Pages.paragraphs(of: empty) }
        #expect(error?.message.contains("no text") == true)
    }

    @Test func aDocumentSavedAsAFolderIsReadToo() throws {
        // Pages can save a document as a folder ("package") with the index zipped inside it.
        let zipped = try document(
            "Index.zip", files: ["Index/Document.iwa": packed(storage(1, kind: 0, "In a package"))])
        let package = dir.appendingPathComponent("package.pages")
        try FileManager.default.createDirectory(at: package, withIntermediateDirectories: false)
        try FileManager.default.moveItem(at: zipped, to: package.appendingPathComponent("Index.zip"))
        #expect(try Pages.paragraphs(of: package).map(\.text) == ["In a package"])
    }

    @Test func aFailedConversionLeavesNothingBehind() throws {
        let fake = dir.appendingPathComponent("fake.pages")
        try Data("just some text".utf8).write(to: fake)
        for id in ["txt", "docx"] {
            #expect(throws: ConvertError.self) {
                try DocConv.textutil(fake, try #require(Targets.byID(id)), runner: Runner())
            }
        }
        #expect(throws: ConvertError.self) { try DocConv.markdown(fake, runner: Runner()) }
        #expect(try FileManager.default.contentsOfDirectory(atPath: dir.path) == ["fake.pages"])
    }
}
