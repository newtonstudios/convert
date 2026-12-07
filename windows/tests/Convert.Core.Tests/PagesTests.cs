using System.IO.Compression;
using System.Text;
using Convert.Core;
using UglyToad.PdfPig;
using Xunit;

namespace Convert.Core.Tests;

/// <summary>Pages documents: the text and its headings, read from the file itself. Mirrors PagesTests.swift.</summary>
[Collection("Documents")]
public sealed class PagesTests : IDisposable
{
    private readonly string dir = Paths.TempDir();

    public void Dispose() => Paths.TryDelete(dir);

    /// <summary>
    /// A document written by Pages itself (version 15.1), with only its two index files kept. It's
    /// in Tests/Fixtures at the top of the repository, shared with the Mac and Linux tests.
    /// </summary>
    private static string Sample
    {
        get
        {
            for (var folder = new DirectoryInfo(AppContext.BaseDirectory); folder != null; folder = folder.Parent)
            {
                var path = Path.Combine(folder.FullName, "Tests", "Fixtures", "sample.pages");
                if (File.Exists(path)) return path;
            }
            throw new FileNotFoundException($"No Tests\\Fixtures\\sample.pages in a folder above {AppContext.BaseDirectory}");
        }
    }

    private static async Task<string> Run(string input, string targetId)
    {
        var t = Targets.ById(targetId) ?? throw new Exception($"target {targetId} unavailable");
        return (await Converter.ConvertAsync(input, t, new ConvSettings(), new Runner(), _ => { })).Single();
    }

    // Building an index by hand

    private static byte[] Varint(long n)
    {
        var v = (ulong)n;
        var bytes = new List<byte>();
        do
        {
            bytes.Add((byte)((v & 0x7F) | (v > 0x7F ? 0x80u : 0)));
            v >>= 7;
        } while (v > 0);
        return [.. bytes];
    }

    private static byte[] Field(int number, long value) => [.. Varint(number << 3), .. Varint(value)];

    private static byte[] Field(int number, byte[] bytes) => [.. Varint(number << 3 | 2), .. Varint(bytes.Length), .. bytes];

    private static byte[] Field(int number, string text) => Field(number, Encoding.UTF8.GetBytes(text));

    /// <summary>One object with one message, the way the index lists it.</summary>
    private static byte[] IndexObject(long id, int type, byte[] message)
    {
        byte[] info = [.. Field(1, type), .. Field(3, message.Length)];
        byte[] header = [.. Field(1, id), .. Field(2, info)];
        return [.. Varint(header.Length), .. header, .. message];
    }

    private static byte[] Storage(long id, int kind, string text, params (int Start, int Style)[] styles)
    {
        var table = new List<byte>();
        foreach (var (start, style) in styles)
        {
            byte[] entry = [.. Field(1, start), .. Field(2, Field(1, style))];
            table.AddRange(Field(1, entry));
        }
        byte[] message = [.. Field(1, kind), .. Field(3, text), .. Field(5, table.ToArray())];
        return IndexObject(id, 2001, message);
    }

    private static byte[] Style(long id, string? name = null, string? identifier = null, long? parent = null)
    {
        var properties = new List<byte>();
        if (name != null) properties.AddRange(Field(1, name));
        if (identifier != null) properties.AddRange(Field(2, identifier));
        if (parent is { } p) properties.AddRange(Field(3, Field(1, p)));
        return IndexObject(id, 2022, Field(1, properties.ToArray()));
    }

    /// <summary>The index as an .iwa file: Snappy chunks that hold their bytes as they are.</summary>
    private static byte[] Packed(byte[] index)
    {
        var output = new List<byte>();
        for (var start = 0; start < index.Length; start += 60_000)
        {
            var part = index[start..Math.Min(start + 60_000, index.Length)];
            // A literal with a two-byte length.
            byte[] chunk = [.. Varint(part.Length), 61 << 2, (byte)((part.Length - 1) & 0xFF), (byte)((part.Length - 1) >> 8), .. part];
            output.Add(0);
            output.Add((byte)(chunk.Length & 0xFF));
            output.Add((byte)((chunk.Length >> 8) & 0xFF));
            output.Add((byte)(chunk.Length >> 16));
            output.AddRange(chunk);
        }
        return [.. output];
    }

    /// <summary>A .pages file holding the given files, in this order.</summary>
    private string Document(string name, params (string Path, byte[] Bytes)[] files)
    {
        var path = Path.Combine(dir, name);
        using (var file = File.Create(path))
        using (var zip = new ZipArchive(file, ZipArchiveMode.Create))
        {
            foreach (var (entryName, bytes) in files)
            {
                using var entry = zip.CreateEntry(entryName).Open();
                entry.Write(bytes);
            }
        }
        return path;
    }

    /// <summary>A report with a title, two levels of headings and a heading somebody recoloured.</summary>
    private static byte[] Report =>
    [
        .. Style(1, name: "Titel", identifier: "text-0-paragraphstyle-Title"),
        .. Style(2, name: "Überschrift", identifier: "text-11-paragraphstyle-Heading 1"),
        .. Style(3, name: "Heading 2", identifier: "text-12-paragraphstyle-Heading 2"),
        .. Style(4, name: "Body", identifier: "text-20-paragraphstyle-Body 1"),
        .. Style(5, parent: 2),   // "Heading", changed by hand
        .. Storage(10, 0, "Annual report\nSummary\nWe grew.\nNumbers\nRevenue\nIt went up.\n",
            (0, 1), (14, 2), (22, 4), (31, 5), (39, 3), (47, 4)),
    ];

    // A real document

    [Fact]
    public void ADocumentWrittenByPagesGivesItsParagraphs()
    {
        Assert.Equal(
            [
                new Pages.Paragraph("Convert sample"),
                new Pages.Paragraph("This document was written in Pages. It has a heading, a paragraph with some bold words, "
                                    + "and a second paragraph."),
                new Pages.Paragraph("Grüße aus Zürich: äöü, “quotes”, and an emoji-free last line."),
            ],
            Pages.Paragraphs(Sample));
    }

    [Fact]
    public async Task ItIsOfferedEveryDocumentFormatAndConvertsWithoutLibreOffice()
    {
        var input = Path.Combine(dir, "letter [1].pages");
        File.Copy(Sample, input);
        Assert.Equal(MediaKind.Document, Sniff.KindOf(input));
        var offered = Targets.Groups(new HashSet<MediaKind> { MediaKind.Document }).SelectMany(g => g.Targets).Select(t => t.Id);
        Assert.Equal(["pdf-doc", "docx", "doc", "odt", "rtf", "txt", "html"], offered);
        // Like HTML: to PDF and HTML without LibreOffice, to the rest with it.
        Assert.False(DocConv.NeedsLibreOffice(input, Targets.ById("pdf-doc")!));
        Assert.False(DocConv.NeedsLibreOffice(input, Targets.ById("html")!));
        Assert.True(DocConv.NeedsLibreOffice(input, Targets.ById("txt")!));
        Assert.True(DocConv.NeedsLibreOffice(input, Targets.ById("docx")!));

        var html = await Run(input, "html");
        Assert.Equal(Path.Combine(dir, "letter [1].html"), html);
        var page = File.ReadAllText(html, Encoding.UTF8);
        Assert.Contains("<p>Grüße aus Zürich: äöü, “quotes”, and an emoji-free last line.</p>", page);
        Assert.Contains("<title>letter [1]</title>", page);
        // Nothing about where the conversion ran.
        Assert.DoesNotContain(Path.GetTempPath().TrimEnd('\\'), page, StringComparison.OrdinalIgnoreCase);

        var pdf = await Run(input, "pdf-doc");
        Assert.Equal(Path.Combine(dir, "letter [1].pdf"), pdf);
        using var doc = PdfDocument.Open(pdf);
        Assert.Contains("Grüße aus Zürich", string.Concat(doc.GetPages().Select(p => p.Text)));
    }

    [LibreOfficeFact]
    public async Task ItConvertsToTheFormatsThatNeedLibreOffice()
    {
        var input = Path.Combine(dir, "letter.pages");
        File.Copy(Sample, input);
        Assert.Contains("Grüße aus Zürich: äöü, “quotes”", File.ReadAllText(await Run(input, "txt"), Encoding.UTF8));
        Assert.Contains("written in Pages", File.ReadAllText(await Run(input, "rtf")));
        using (var docx = ZipFile.OpenRead(await Run(input, "docx")))
        {
            using var reader = new StreamReader(docx.GetEntry("word/document.xml")!.Open());
            Assert.Contains("This document was written in Pages.", reader.ReadToEnd());
        }
        using (var odt = ZipFile.OpenRead(await Run(input, "odt")))
        {
            using var reader = new StreamReader(odt.GetEntry("content.xml")!.Open());
            Assert.Contains("This document was written in Pages.", reader.ReadToEnd());
        }
        Assert.True(new FileInfo(await Run(input, "doc")).Length > 0);
    }

    // Headings and order

    [Fact]
    public void HeadingsComeFromTheParagraphStyles()
    {
        Assert.Equal(
            [
                new Pages.Paragraph("Annual report", 1),
                new Pages.Paragraph("Summary", 1),
                new Pages.Paragraph("We grew."),
                new Pages.Paragraph("Numbers", 1),   // the recoloured heading is still a heading
                new Pages.Paragraph("Revenue", 2),
                new Pages.Paragraph("It went up."),
            ],
            Pages.ParagraphsInIndex(Report));
    }

    [Fact]
    public void HeadingLevelsGoByTheStyleIdentifier()
    {
        Assert.Equal(1, Pages.HeadingLevel("text-0-paragraphstyle-Title"));
        Assert.Equal(1, Pages.HeadingLevel("text-11-paragraphstyle-Heading 1"));
        Assert.Equal(2, Pages.HeadingLevel("text-12-paragraphstyle-Heading 2"));
        Assert.Equal(3, Pages.HeadingLevel("text-14-paragraphstyle-Heading 4"));
        Assert.Equal(1, Pages.HeadingLevel("Heading"));   // a style with only a name
        Assert.Equal(0, Pages.HeadingLevel("text-20-paragraphstyle-Body 1"));
        Assert.Equal(0, Pages.HeadingLevel("text-6-paragraphstyle-Subtitle"));
        Assert.Equal(0, Pages.HeadingLevel("Heading Red"));
        Assert.Equal(0, Pages.HeadingLevel(""));
    }

    [Fact]
    public async Task HtmlKeepsTheHeadings()
    {
        var input = Document("report.pages", ("Index/Document.iwa", Packed(Report)));
        var html = File.ReadAllText(await Run(input, "html"), Encoding.UTF8);
        Assert.Contains("<h1>Annual report</h1>\n<h1>Summary</h1>\n<p>We grew.</p>\n<h1>Numbers</h1>\n<h2>Revenue</h2>\n<p>It went up.</p>\n", html);
    }

    [Fact]
    public void TheHtmlPageEscapesTheTextAndLinksNothing()
    {
        var html = DocConv.PagesHtml(
            [new Pages.Paragraph("1. *Not* a list"), new Pages.Paragraph(""), new Pages.Paragraph("Costs & <b>\"x\"", 2)], "A & B");
        Assert.Contains("<meta charset=\"utf-8\">", html);
        Assert.Contains("<title>A &amp; B</title>", html);
        Assert.Contains("<p>1. *Not* a list</p>\n<h2>Costs &amp; &lt;b&gt;&quot;x&quot;</h2>\n", html);   // the empty one left out
        Assert.DoesNotContain("<b>", html);
        Assert.DoesNotContain("href", html);
        Assert.DoesNotContain("src=", html);
        Assert.DoesNotContain("url(", html);
    }

    [Fact]
    public void TextBoxesAndFootnotesFollowTheBodyAndHeadersAreLeftOut()
    {
        byte[] index =
        [
            .. Storage(1, 3, "In a box"),
            .. Storage(2, 1, "Page header"),
            .. Storage(3, 2, "A footnote"),
            .. Storage(4, 5, "A table cell"),
            .. Storage(5, 0, "The body"),
        ];
        Assert.Equal(["The body", "In a box", "A footnote"], Pages.ParagraphsInIndex(index).Select(p => p.Text));
    }

    [Fact]
    public void EveryIndexFileIsRead()
    {
        // A long document is spread over several files, some of them in folders.
        var input = Document("long.pages",
            ("Index/Document.iwa", Packed(Storage(1, 0, "First part", (0, 7)))),
            ("Index/Document-2.iwa", Packed(Storage(2, 3, "Second part"))),
            ("Index/Tables/DataList-3.iwa", Packed(Storage(3, 0, "Third part"))),
            ("Index/DocumentStylesheet.iwa", Packed(Style(7, identifier: "text-0-paragraphstyle-Title"))),
            ("preview.jpg", new byte[] { 0xFF, 0xD8, 0xFF }));
        Assert.Equal(
            [new Pages.Paragraph("First part", 1), new Pages.Paragraph("Third part"), new Pages.Paragraph("Second part")],
            Pages.Paragraphs(input));
    }

    // Paragraphs

    [Fact]
    public void TextIsCutIntoParagraphs()
    {
        Assert.Equal(["One", "Two", "Three", "Four"], Pages.Split("One\nTwo\rThree\u2029Four", []).Select(p => p.Text));
        // A line break stays inside its paragraph; a picture's place leaves nothing behind.
        Assert.Equal(["Dear all, hello"], Pages.Split("Dear all,\u2028hello\uFFFC\n", []).Select(p => p.Text));
        // Page and section breaks end a paragraph too.
        Assert.Equal(["End of one", "Start of two"], Pages.Split("End of one\u0005Start of two", []).Select(p => p.Text));
        // One empty line between paragraphs at most, none at the ends.
        Assert.Equal(["One", "", "Two"], Pages.Split("\n\nOne\n\n\n\nTwo\n\n", []).Select(p => p.Text));
        Assert.Empty(Pages.Split("", []));
    }

    [Fact]
    public void StylePositionsCountTheWayPagesDoes()
    {
        // An emoji is two units in UTF-16, which is what Pages counts in, and how a string is indexed.
        Assert.Equal(
            [new Pages.Paragraph("Hi 👋"), new Pages.Paragraph("Heading", 2), new Pages.Paragraph("Body")],
            Pages.Split("Hi 👋\nHeading\nBody", [(0, 0), (6, 2), (14, 0)]));
        // An empty paragraph is never a heading.
        Assert.All(Pages.Split("\nText", [(0, 1), (1, 0)]), p => Assert.Equal(0, p.Level));
    }

    // Unpacking

    [Fact]
    public void SnappyRepeatsAreUnpacked()
    {
        // Ten times "a": one "a", then "nine more of what's one back".
        Assert.Equal(Enumerable.Repeat((byte)0x61, 10).ToArray(), Iwa.Unpack([0, 5, 0, 0, 0x0A, 0x00, 0x61, 0x15, 0x01], 100));
        // "abababab": "ab", then "six more of what's two back", which runs into what it writes.
        Assert.Equal("abababab"u8.ToArray(), Iwa.Unpack([0, 6, 0, 0, 0x08, 0x04, 0x61, 0x62, 0x09, 0x02], 100));
        // Two chunks in a row, as when several files are read one after the other.
        Assert.Equal("xy"u8.ToArray(), Iwa.Unpack([0, 3, 0, 0, 0x01, 0x00, 0x78, 0, 3, 0, 0, 0x01, 0x00, 0x79], 100));
        // The hand-made index survives the trip through Snappy.
        Assert.Equal(Pages.ParagraphsInIndex(Report), Pages.ParagraphsInIndex(Iwa.Unpack(Packed(Report), 1 << 20)));
    }

    [Fact]
    public void DamagedDataFailsCleanly()
    {
        byte[][] damaged =
        [
            [0, 5, 0, 0, 0x0A, 0x00, 0x61, 0x15],         // cut off
            [0, 9, 0, 0, 0x0A, 0x00, 0x61, 0x15, 0x01],   // a chunk longer than the file
            [0, 5, 0, 0, 0x0A, 0x00, 0x61, 0x15, 0x05],   // "the same as five back", with one byte written
            [0, 5, 0, 0, 0x0A, 0x00, 0x61, 0x15, 0x00],   // "zero back"
            [0, 5, 0, 0, 0x03, 0x00, 0x61, 0x15, 0x01],   // unpacks to more than it says
            [0, 3, 0, 0, 0x05, 0x00, 0x61],               // … and to less
            [1, 3, 0, 0, 0x01, 0x00, 0x61],               // not a chunk
            [0, 3, 0],                                    // no room for a length
        ];
        foreach (var bytes in damaged) Assert.Throws<ConvertException>(() => Iwa.Unpack(bytes, 100));
        // A file that claims to unpack to more than is allowed is refused before anything is unpacked.
        var big = Assert.Throws<ConvertException>(() => Iwa.Unpack([0, 5, 0, 0, 0x0A, 0x00, 0x61, 0x15, 0x01], 9));
        Assert.Contains("too big", big.Message);

        byte[] longMessage = [.. Field(1, 2001), .. Field(3, 50)];
        byte[][] brokenIndexes =
        [
            [0x05, 0x08],                                // a header longer than the index
            [.. Varint(4), .. Field(2, longMessage)],    // a message longer than the index
            IndexObject(1, 2001, [0x0B]),                // a kind of field that doesn't exist any more
            IndexObject(1, 2001, [0x1A, 0x7F, 0x41]),    // text longer than its message
            IndexObject(1, 2001, [0x08]),                // a number that never ends
        ];
        foreach (var index in brokenIndexes) Assert.Throws<ConvertException>(() => Pages.ParagraphsInIndex(index));
    }

    [Fact]
    public void AnArchiveThatSaysItIsTooBigIsRefusedBeforeItIsRead()
    {
        var input = Document("big.pages", ("Index/Document.iwa", Packed(Report)));
        var e = Assert.Throws<ConvertException>(() => Pages.Index(input, 50));
        Assert.Contains("too big", e.Message);
    }

    // Documents Convert can't read

    [Fact]
    public void UnreadableDocumentsSayWhy()
    {
        // A password: the index is encrypted, so it doesn't start like one.
        var locked = Document("locked.pages", ("Index/Document.iwa", new byte[] { 0x8F, 0x12, 0x77, 0x01 }));
        Assert.Contains("password", Assert.Throws<ConvertException>(() => Pages.Paragraphs(locked)).Message);

        // Pages ’09 and earlier kept the document as XML.
        var old = Document("old.pages", ("index.xml", "<sl:document/>"u8.ToArray()));
        Assert.Contains("’09", Assert.Throws<ConvertException>(() => Pages.Paragraphs(old)).Message);

        // Not a Pages document at all.
        var fake = Path.Combine(dir, "fake.pages");
        File.WriteAllText(fake, "just some text");
        Assert.Equal("Couldn't read this Pages document", Assert.Throws<ConvertException>(() => Pages.Paragraphs(fake)).Message);

        // Only pictures and tables: nothing to take.
        var empty = Document("empty.pages", ("Index/Document.iwa", Packed(Storage(1, 5, "Cell"))));
        Assert.Contains("no text", Assert.Throws<ConvertException>(() => Pages.Paragraphs(empty)).Message);
    }

    [Theory]
    [InlineData("html")]
    [InlineData("pdf-doc")]
    [InlineData("txt")]
    [InlineData("docx")]
    public async Task AFailedConversionLeavesNothingBehind(string target)
    {
        var fake = Path.Combine(dir, "fake.pages");
        File.WriteAllText(fake, "just some text");
        await Assert.ThrowsAsync<ConvertException>(() => Run(fake, target));
        Assert.Equal(["fake.pages"], Directory.GetFileSystemEntries(dir).Select(Path.GetFileName));
    }
}
