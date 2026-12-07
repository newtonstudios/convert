using System.Globalization;
using System.IO.Compression;
using System.Text;

namespace Convert.Core;

/// <summary>
/// Pages documents (.pages): their text, read straight from the file. Pages isn't needed. Mirrors
/// Sources/Convert/Pages.swift.
/// </summary>
/// <remarks>
/// A .pages file is a zip archive. The document is in its <c>Index/*.iwa</c> files, a format Apple
/// hasn't published: Snappy-compressed chunks holding a list of Protocol Buffers messages. Convert
/// reads only what it needs from it, the text and which paragraphs are headings, and steps over
/// everything else. So what comes out is text only: no pictures, tables, fonts or page layout.
/// </remarks>
public static class Pages
{
    /// <param name="Text">The paragraph's text.</param>
    /// <param name="Level">0 for body text, 1 for a title or top heading, 2 and 3 for the headings below it.</param>
    public sealed record Paragraph(string Text, int Level = 0);

    public static bool IsPages(string path) => Path.GetExtension(path).Equals(".pages", StringComparison.OrdinalIgnoreCase);

    internal static ConvertException Unreadable() => new("Couldn't read this Pages document");

    private static ConvertException TooBig() => new("This Pages document is too big to convert");

    /// <summary>No real document's text and styles come near this; a file that claims more is refused.</summary>
    public const int MaximumUnpacked = 256 << 20;

    // Reading

    /// <summary>The document's paragraphs: the body first, then text boxes and footnotes.</summary>
    public static List<Paragraph> Paragraphs(string path)
    {
        var paragraphs = ParagraphsInIndex(Index(path, MaximumUnpacked));
        if (!paragraphs.Any(p => p.Text.Length > 0)) throw new ConvertException("This Pages document has no text Convert can read");
        return paragraphs;
    }

    /// <summary>Every <c>.iwa</c> file of the document, unpacked and joined.</summary>
    internal static byte[] Index(string path, int limit)
    {
        var packed = Packed(path, limit);
        if (packed.Length == 0)
        {
            throw new ConvertException(
                "Convert can't read this Pages document. It may be from Pages ’09 or earlier: "
                + "open it in Pages and save it again, or export it from there");
        }
        // Chunks start with a zero byte. A document with a password is encrypted and doesn't.
        if (packed[0] != 0) throw new ConvertException("This Pages document is protected with a password");
        return Iwa.Unpack(packed, limit);
    }

    /// <summary>
    /// The <c>.iwa</c> files as they are in the archive, one after the other: an .iwa file is a row of
    /// chunks, so several of them in a row still are. Long documents have more of them, some in
    /// folders (<c>Index/Tables/…</c>).
    /// </summary>
    private static byte[] Packed(string path, int limit)
    {
        try
        {
            using var file = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read);
            using var zip = new ZipArchive(file, ZipArchiveMode.Read);
            var entries = zip.Entries.Where(e => e.FullName.StartsWith("Index/", StringComparison.Ordinal)
                                                 && e.FullName.EndsWith(".iwa", StringComparison.OrdinalIgnoreCase)).ToList();
            // What the archive says first; then what is really there, which may be more.
            if (entries.Sum(e => e.Length) > limit) throw TooBig();
            using var packed = new MemoryStream();
            var buffer = new byte[81920];
            foreach (var entry in entries)
            {
                using var data = entry.Open();
                int n;
                while ((n = data.Read(buffer, 0, buffer.Length)) > 0)
                {
                    if (packed.Length + n > limit) throw TooBig();
                    packed.Write(buffer, 0, n);
                }
            }
            return packed.ToArray();
        }
        // Not a zip archive, or a damaged one.
        catch (Exception e) when (e is InvalidDataException or NotSupportedException)
        {
            throw Unreadable();
        }
    }

    /// <summary>
    /// Finds the text in the unpacked index: the messages that hold text ("storages"), and the
    /// paragraph styles that say which of their paragraphs are headings.
    /// </summary>
    public static List<Paragraph> ParagraphsInIndex(byte[] index)
    {
        var storages = new List<(long Kind, string Text, List<(long Start, long Style)> Styles)>();
        var styles = new Dictionary<long, (string Name, long? Parent)>();
        Iwa.Messages(index, (id, type, message) =>
        {
            switch (type)
            {
                case 2001 or 2005:   // TSWP.StorageArchive
                    {
                        long kind = 0;
                        var text = new StringBuilder();
                        var runs = new List<(long Start, long Style)>();
                        foreach (var item in message.Fields())
                        {
                            if (item.Number == 1 && item.Bytes == null) kind = item.Value;
                            else if (item.Number == 3 && item.Bytes is { } part) text.Append(part.Text());
                            else if (item.Number == 5 && item.Bytes is { } table)
                            {
                                // Paragraph styles: from which character each one applies.
                                foreach (var row in table.Fields())
                                {
                                    if (row.Number != 1 || row.Bytes is not { } entry) continue;
                                    long start = 0;
                                    long style = 0;
                                    foreach (var f in entry.Fields())
                                    {
                                        if (f.Number == 1 && f.Bytes == null) start = f.Value;
                                        if (f.Number == 2 && f.Bytes is { } reference) style = reference.FirstNumber(1) ?? 0;
                                    }
                                    runs.Add((start, style));
                                }
                            }
                        }
                        storages.Add((kind, text.ToString(), runs));
                        break;
                    }
                case 2022:   // TSWP.ParagraphStyleArchive: field 1 is the style's name, identifier and parent.
                    {
                        if (message.FirstBytes(1) is not { } properties) return;
                        var identifier = properties.FirstBytes(2)?.Text();
                        var name = properties.FirstBytes(1)?.Text();
                        // The identifier is the same in every language; the name is what the user sees.
                        styles[id] = (identifier ?? name ?? "", properties.FirstBytes(3)?.FirstNumber(1));
                        break;
                    }
            }
        });

        // A style changed by hand ("Heading, but blue") has no name of its own: its parent's counts.
        int LevelOfStyle(long style)
        {
            long? id = style;
            for (var step = 0; step < 8; step++)
            {
                if (id is not { } current || !styles.TryGetValue(current, out var found)) return 0;
                if (found.Name.Length > 0) return HeadingLevel(found.Name);
                id = found.Parent;
            }
            return 0;
        }

        // Kinds: 0 body, 1 header or footer, 2 footnote, 3 text box, 4 note, 5 table cell.
        // A header or footer would repeat on every page, and tables aren't carried over.
        var paragraphs = new List<Paragraph>();
        foreach (var kind in new long[] { 0, 3, 2 })
        {
            foreach (var storage in storages.Where(s => s.Kind == kind))
                paragraphs.AddRange(Split(storage.Text, storage.Styles.Select(r => (r.Start, LevelOfStyle(r.Style))).ToList()));
        }
        return paragraphs;
    }

    /// <summary>"Title", "Heading 1", "Heading 2" … at the end of a style's identifier (or as its name).</summary>
    public static int HeadingLevel(string style)
    {
        const string marker = "paragraphstyle-";
        var at = style.LastIndexOf(marker, StringComparison.Ordinal);
        var name = at >= 0 ? style[(at + marker.Length)..] : style;
        if (name is "Title" or "Heading") return 1;
        if (!name.StartsWith("Heading ", StringComparison.Ordinal)
            || !int.TryParse(name.AsSpan("Heading ".Length), NumberStyles.AllowLeadingSign, CultureInfo.InvariantCulture, out var n)
            || n < 1)
            return 0;
        return Math.Min(n, 3);
    }

    /// <summary>
    /// Cuts a storage's text into paragraphs. <paramref name="styles"/> says from which character
    /// (counted the way Pages does, in UTF-16, which is how a string is indexed) each heading level applies.
    /// </summary>
    public static List<Paragraph> Split(string text, IReadOnlyList<(long Start, int Level)> styles)
    {
        var paragraphs = new List<Paragraph>();
        var current = new StringBuilder();
        var start = 0;
        void End(int position)
        {
            var level = styles.LastOrDefault(s => s.Start <= start).Level;
            var line = current.ToString().Trim();
            paragraphs.Add(new Paragraph(line, line.Length == 0 ? 0 : level));
            current.Clear();
            start = position + 1;
        }
        for (var i = 0; i < text.Length; i++)
        {
            switch (text[i])
            {
                case '\n' or '\r' or '\u2029' or '\u0004' or '\u0005' or '\u000C':   // paragraph, section, page and column breaks
                    End(i);
                    break;
                case '\u000B' or '\u2028':   // a line break inside a paragraph
                    current.Append(' ');
                    break;
                case '\uFFFC' or '\u000E' or '\uFEFF':   // where a picture, table or footnote mark sits
                    break;
                default:
                    current.Append(text[i]);
                    break;
            }
        }
        if (current.Length > 0) End(text.Length);
        // Not more than one empty paragraph in a row, and none at either end.
        var tidy = new List<Paragraph>();
        foreach (var p in paragraphs)
        {
            if (!(p.Text.Length == 0 && (tidy.Count == 0 || tidy[^1].Text.Length == 0))) tidy.Add(p);
        }
        if (tidy.Count > 0 && tidy[^1].Text.Length == 0) tidy.RemoveAt(tidy.Count - 1);
        return tidy;
    }
}

/// <summary>Just enough of Apple's .iwa format to walk its messages.</summary>
internal static class Iwa
{
    /// <summary>A stretch of the unpacked index: one message, or one field inside a message.</summary>
    internal readonly record struct Slice(byte[] Source, int Start, int End)
    {
        public string Text() => Encoding.UTF8.GetString(Source, Start, End - Start);

        /// <summary>
        /// The fields of a Protocol Buffers message: a number, or bytes. All of them are read, so a
        /// damaged message is found out even when what's wanted comes first.
        /// </summary>
        public List<Field> Fields()
        {
            var fields = new List<Field>();
            var i = Start;
            while (i < End)
            {
                var key = Varint(Source, ref i, End);
                var number = key >> 3;
                switch (key & 7)
                {
                    case 0:
                        fields.Add(new Field(number, Varint(Source, ref i, End), null));
                        break;
                    case 1:
                        i += 8;
                        break;
                    case 5:
                        i += 4;
                        break;
                    case 2:
                        var length = Varint(Source, ref i, End);
                        if (length < 0 || length > End - i) throw Pages.Unreadable();
                        fields.Add(new Field(number, 0, new Slice(Source, i, i + (int)length)));
                        i += (int)length;
                        break;
                    default:
                        throw Pages.Unreadable();
                }
                if (i > End) throw Pages.Unreadable();
            }
            return fields;
        }

        public long? FirstNumber(long wanted) => Fields().FirstOrDefault(f => f.Number == wanted && f.Bytes == null)?.Value;

        public Slice? FirstBytes(long wanted) => Fields().FirstOrDefault(f => f.Number == wanted && f.Bytes != null)?.Bytes;
    }

    /// <summary>A field of a message: its number, and its value (a number) or its bytes.</summary>
    internal sealed record Field(long Number, long Value, Slice? Bytes);

    /// <summary>
    /// Unpacks an .iwa file: chunks of a zero byte, a three-byte length and that many bytes of
    /// Snappy-compressed data.
    /// </summary>
    public static byte[] Unpack(byte[] packed, int limit)
    {
        var output = Array.Empty<byte>();
        var count = 0;
        var i = 0;
        while (i < packed.Length)
        {
            if (packed[i] != 0 || i + 4 > packed.Length) throw Pages.Unreadable();
            var length = packed[i + 1] | packed[i + 2] << 8 | packed[i + 3] << 16;
            i += 4;
            if (length > packed.Length - i) throw Pages.Unreadable();
            Unsnappy(packed, i, i + length, ref output, ref count, limit);
            i += length;
        }
        Array.Resize(ref output, count);
        return output;
    }

    /// <summary>
    /// Snappy: the unpacked length, then pieces that are either new bytes or "the same as that many
    /// bytes, this far back".
    /// </summary>
    private static void Unsnappy(byte[] b, int i, int end, ref byte[] output, ref int count, int limit)
    {
        var start = count;
        var expected = Varint(b, ref i, end);
        if (expected < 0) throw Pages.Unreadable();
        if (expected > limit - start) throw new ConvertException("This Pages document is too big to convert");
        var needed = start + (int)expected;
        if (output.Length < needed) Array.Resize(ref output, Math.Max(needed, (int)Math.Min(limit, 2L * output.Length)));

        while (i < end)
        {
            int tag = b[i++];
            long length = tag >> 2;
            if ((tag & 3) == 0)
            {
                if (length >= 60) length = Little(b, ref i, end, (int)length - 59);
                length += 1;
                if (length > end - i || count - start + length > expected) throw Pages.Unreadable();
                Array.Copy(b, i, output, count, (int)length);
                count += (int)length;
                i += (int)length;
                continue;
            }
            long offset;
            switch (tag & 3)
            {
                case 1:
                    length = ((tag >> 2) & 7) + 4;
                    offset = (long)(tag >> 5) << 8 | Little(b, ref i, end, 1);
                    break;
                case 2:
                    length += 1;
                    offset = Little(b, ref i, end, 2);
                    break;
                default:
                    length += 1;
                    offset = Little(b, ref i, end, 4);
                    break;
            }
            if (offset <= 0 || offset > count - start || count - start + length > expected) throw Pages.Unreadable();
            // One byte at a time: the copy may run into the bytes it is writing (that's how runs are stored).
            for (var k = 0; k < length; k++)
            {
                output[count] = output[count - (int)offset];
                count++;
            }
        }
        if (count - start != expected) throw Pages.Unreadable();
    }

    /// <summary>An <paramref name="n"/>-byte little-endian number.</summary>
    private static long Little(byte[] b, ref int i, int end, int n)
    {
        if (n > end - i) throw Pages.Unreadable();
        long value = 0;
        for (var k = 0; k < n; k++) value |= (long)b[i + k] << (8 * k);
        i += n;
        return value;
    }

    public static long Varint(byte[] b, ref int i, int end)
    {
        ulong value = 0;
        var shift = 0;
        while (true)
        {
            if (i >= end || shift >= 64) throw Pages.Unreadable();
            var x = b[i++];
            value |= (ulong)(x & 0x7F) << shift;
            if ((x & 0x80) == 0) return unchecked((long)value);
            shift += 7;
        }
    }

    /// <summary>
    /// Calls <paramref name="body"/> for every message in the index, with the id of the object it
    /// belongs to and its type. The index is a row of objects: a length, a header that lists the
    /// object's messages (type and length each), then those messages.
    /// </summary>
    public static void Messages(byte[] index, Action<long, long, Slice> body)
    {
        var i = 0;
        while (i < index.Length)
        {
            var headerLength = Varint(index, ref i, index.Length);
            if (headerLength < 0 || headerLength > index.Length - i) throw Pages.Unreadable();
            var header = new Slice(index, i, i + (int)headerLength);
            i += (int)headerLength;
            long id = 0;
            var listed = new List<(long Type, long Length)>();
            foreach (var item in header.Fields())
            {
                if (item.Number == 1 && item.Bytes == null) id = item.Value;
                if (item.Number == 2 && item.Bytes is { } info) listed.Add((info.FirstNumber(1) ?? 0, info.FirstNumber(3) ?? 0));
            }
            foreach (var (type, length) in listed)
            {
                if (length < 0 || length > index.Length - i) throw Pages.Unreadable();
                body(id, type, new Slice(index, i, i + (int)length));
                i += (int)length;
            }
        }
    }
}
