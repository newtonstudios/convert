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
        // Every size as an 8-bit RGBA PNG, largest first, as the Mac writes them.
        var pngs = new List<(int Size, byte[] Png)>();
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
            pngs.Add((size, square.ToByteArray(MagickFormat.Png32)));
        }
        runner.CheckCancelled();

        if (t.Id == "icns")
        {
            output.Write(Icns(pngs.ToDictionary(p => p.Size, p => p.Png)));
            return;
        }
        // ImageMagick's ICO writer stores 256 px as a 32-bit PNG and the smaller sizes as 32-bit
        // bitmaps with transparency, which is what Windows and browsers expect. But it only uses PNG
        // for a picture that was read from one (it goes by the compression the picture came with),
        // so each size goes in as the PNG it was just made into.
        using var pictures = new MagickImageCollection();
        foreach (var (_, png) in pngs) pictures.Add(new MagickImage(png, MagickFormat.Png));   // the collection disposes them
        pictures.Write(output, MagickFormat.Ico);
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
