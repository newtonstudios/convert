using System.Buffers.Binary;
using System.Text;
using ImageMagick;

namespace Convert.Core;

/// <summary>
/// Icons: ICO (Windows programs, and the favicon of a website) and ICNS (Mac apps). Mirrors Icon.swift.
///
/// An icon file holds the same picture at several fixed sizes, each of them square. So the picture is
/// centred on a transparent square (padded, never cropped or stretched) and scaled to every size the
/// format has, up to the picture's own: a small picture isn't blown up to fill the big ones.
/// </summary>
public static class Icon
{
    public static readonly IReadOnlyList<int> IcoSizes = [16, 32, 48, 256];
    public static readonly IReadOnlyList<int> IcnsSizes = [16, 32, 64, 128, 256, 512, 1024];

    /// <summary>The largest picture an icon holds; a drawing (SVG) is rendered this big for one.</summary>
    public const int Largest = 1024;

    public static IReadOnlyList<int> SizesFor(Target t) => t.Id == "icns" ? IcnsSizes : IcoSizes;

    /// <summary>
    /// The sizes that go into the file for a picture whose longer side is <paramref name="longest"/>
    /// pixels. A picture smaller than the smallest size still gets that one.
    /// </summary>
    public static List<int> Sizes(IReadOnlyList<int> all, int longest)
    {
        var fitting = all.Where(size => size <= longest).ToList();
        return fitting.Count > 0 ? fitting : [all[0]];
    }

    /// <summary>Writes a decoded and oriented picture as the icon <paramref name="t"/> stands for.</summary>
    public static void Write(MagickImage img, Target t, Stream output, Runner runner)
    {
        // Icons are sRGB; a CMYK or grey picture would otherwise reach the ICO and PNG writers as it is.
        img.ColorSpace = ColorSpace.sRGB;
        // Largest first, as the Mac writes them. An ICNS holds every size as an 8-bit RGBA PNG; an ICO
        // holds 256 px that way and the smaller sizes as bitmaps, which is what Windows and browsers expect.
        var pictures = new List<(int Size, byte[] Data)>();
        foreach (var size in Sizes(SizesFor(t), (int)Math.Max(img.Width, img.Height)).OrderDescending())
        {
            runner.CheckCancelled();
            // Every size is scaled from the full picture, not from the size above it, which would
            // blur it once more each time. ImageMagick's default filter is chosen per picture for
            // quality (Lanczos for a plain shrink).
            using var scaled = img.Clone();
            scaled.Resize(new MagickGeometry((uint)size, (uint)size));   // fits inside, keeps aspect
            using var square = new MagickImage(MagickColors.Transparent, (uint)size, (uint)size);
            square.Composite(scaled, Gravity.Center, CompositeOperator.Over);
            if (t.Id == "icns" || size >= 256)
            {
                pictures.Add((size, square.ToByteArray(MagickFormat.Png32)));
                continue;
            }
            square.Alpha(AlphaAction.Set);
            var bgra = square.GetPixels().ToByteArray(PixelMapping.BGRA) ?? throw new ConvertException("Couldn't read the image pixels");
            pictures.Add((size, IcoBitmap(size, bgra)));
        }
        runner.CheckCancelled();
        output.Write(t.Id == "icns" ? Icns(pictures.ToDictionary(p => p.Size, p => p.Data)) : Ico(pictures));
    }

    /// <summary>
    /// An ICO file holding these pictures, each already in the form it's stored in (a PNG, or
    /// <see cref="IcoBitmap"/>). ImageMagick's own ICO writer only stores 256 px as PNG for some
    /// pictures, going by how they were compressed when read, and the file is simple enough to
    /// write here: a list of the pictures with their sizes, then the pictures. All little-endian.
    /// </summary>
    public static byte[] Ico(IReadOnlyList<(int Size, byte[] Data)> pictures)
    {
        var file = new byte[6 + pictures.Sum(p => 16 + p.Data.Length)];
        BinaryPrimitives.WriteUInt16LittleEndian(file.AsSpan(2), 1);   // an icon, not a cursor
        BinaryPrimitives.WriteUInt16LittleEndian(file.AsSpan(4), (ushort)pictures.Count);
        var entry = 6;
        var at = 6 + 16 * pictures.Count;
        foreach (var (size, data) in pictures)
        {
            // One byte each for width and height, so 256 is written as 0.
            file[entry] = file[entry + 1] = (byte)(size >= 256 ? 0 : size);
            BinaryPrimitives.WriteUInt16LittleEndian(file.AsSpan(entry + 4), 1);    // colour planes
            BinaryPrimitives.WriteUInt16LittleEndian(file.AsSpan(entry + 6), 32);   // bits a pixel
            BinaryPrimitives.WriteUInt32LittleEndian(file.AsSpan(entry + 8), (uint)data.Length);
            BinaryPrimitives.WriteUInt32LittleEndian(file.AsSpan(entry + 12), (uint)at);
            data.CopyTo(file, at);
            entry += 16;
            at += data.Length;
        }
        return file;
    }

    /// <summary>
    /// One of an ICO's smaller pictures: a bitmap header, the pixels from the bottom row up with their
    /// transparency, and a one-bit mask of the see-through pixels for programs that don't read the
    /// transparency. <paramref name="bgra"/> is the picture from the top row down, four bytes a pixel.
    /// </summary>
    public static byte[] IcoBitmap(int size, byte[] bgra)
    {
        var row = size * 4;
        var maskRow = (size + 31) / 32 * 4;   // rows of the mask are padded to four bytes
        var mask = 40 + row * size;
        var data = new byte[mask + maskRow * size];
        BinaryPrimitives.WriteInt32LittleEndian(data, 40);                       // the header's length
        BinaryPrimitives.WriteInt32LittleEndian(data.AsSpan(4), size);
        BinaryPrimitives.WriteInt32LittleEndian(data.AsSpan(8), size * 2);       // the picture and its mask
        BinaryPrimitives.WriteUInt16LittleEndian(data.AsSpan(12), 1);            // colour planes
        BinaryPrimitives.WriteUInt16LittleEndian(data.AsSpan(14), 32);           // bits a pixel
        BinaryPrimitives.WriteInt32LittleEndian(data.AsSpan(20), data.Length - 40);
        for (var y = 0; y < size; y++)
        {
            var from = (size - 1 - y) * row;
            bgra.AsSpan(from, row).CopyTo(data.AsSpan(40 + y * row));
            for (var x = 0; x < size; x++)
            {
                if (bgra[from + x * 4 + 3] == 0) data[mask + y * maskRow + x / 8] |= (byte)(0x80 >> (x % 8));
            }
        }
        return data;
    }

    /// <summary>
    /// The slots of an ICNS file, in the order they're written, and the pixel size each one holds.
    /// The last four are the "@2x" versions (a 16-point icon on a Retina screen is 32 pixels), so
    /// most sizes sit in two slots.
    /// </summary>
    public static readonly IReadOnlyList<(string Type, int Size)> IcnsSlots =
    [
        ("icp4", 16), ("icp5", 32), ("ic07", 128), ("ic08", 256), ("ic09", 512), ("ic10", 1024),
        ("ic11", 32), ("ic12", 64), ("ic13", 256), ("ic14", 512),
    ];

    /// <summary>
    /// An ICNS file holding these PNGs, by pixel size. ImageMagick can't write ICNS, and it is simple
    /// enough to write here: a list of PNGs with a name and a length each, all lengths big-endian and
    /// counting their own header.
    /// </summary>
    public static byte[] Icns(IReadOnlyDictionary<int, byte[]> pngs)
    {
        var entries = IcnsSlots.Where(slot => pngs.ContainsKey(slot.Size)).Select(slot => (slot.Type, Png: pngs[slot.Size])).ToList();
        var file = new byte[8 + entries.Sum(e => 8 + e.Png.Length)];
        "icns"u8.CopyTo(file);
        BinaryPrimitives.WriteUInt32BigEndian(file.AsSpan(4), (uint)file.Length);
        var at = 8;
        foreach (var (type, png) in entries)
        {
            Encoding.ASCII.GetBytes(type, file.AsSpan(at, 4));
            BinaryPrimitives.WriteUInt32BigEndian(file.AsSpan(at + 4), (uint)(8 + png.Length));
            png.CopyTo(file, at + 8);
            at += 8 + png.Length;
        }
        return file;
    }
}
