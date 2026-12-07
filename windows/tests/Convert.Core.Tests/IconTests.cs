using System.Buffers.Binary;
using System.Text;
using Convert.Core;
using ImageMagick;
using Xunit;

namespace Convert.Core.Tests;

/// <summary>ICO and ICNS: which sizes go in, the ICNS file itself, and real conversions read back.</summary>
public sealed class IconTests : IDisposable
{
    private readonly string dir = Paths.TempDir();

    public void Dispose() => Paths.TryDelete(dir);

    private static async Task<string> Run(string input, string targetId, ConvSettings? s = null)
    {
        var t = Targets.ById(targetId) ?? throw new Exception($"target {targetId} unavailable");
        return (await Converter.ConvertAsync(input, t, s ?? new ConvSettings(), new Runner(), _ => { })).Single();
    }

    /// <summary>A see-through PNG, wider than high, with an opaque red square at its left end.</summary>
    private string Picture(uint width, uint height)
    {
        var path = Path.Combine(dir, $"picture {width}x{height}.png");
        using var img = new MagickImage(MagickColors.Transparent, width, height);
        img.Draw(new ImageMagick.Drawing.Drawables().FillColor(MagickColors.Red).Rectangle(0, 0, height - 1, height - 1));
        using var f = File.Create(path);
        img.Write(f, MagickFormat.Png);
        return path;
    }

    /// <summary>The pictures in an ICO file, by size, from its directory.</summary>
    private static List<(int Size, byte[] Data)> ReadIco(byte[] file)
    {
        Assert.Equal(0x0000_0100u, BinaryPrimitives.ReadUInt32BigEndian(file));
        var frames = new List<(int Size, byte[] Data)>();
        var count = BinaryPrimitives.ReadUInt16LittleEndian(file.AsSpan(4));
        for (var i = 0; i < count; i++)
        {
            var entry = file.AsSpan(6 + 16 * i, 16);
            // 0 stands for 256.
            var width = entry[0] == 0 ? 256 : entry[0];
            var height = entry[1] == 0 ? 256 : entry[1];
            Assert.Equal(width, height);
            var length = (int)BinaryPrimitives.ReadUInt32LittleEndian(entry[8..]);
            var offset = (int)BinaryPrimitives.ReadUInt32LittleEndian(entry[12..]);
            frames.Add((width, file[offset..(offset + length)]));
        }
        return frames;
    }

    /// <summary>The entries of an ICNS file, in order, checking that the lengths add up.</summary>
    private static List<(string Type, byte[] Data)> ReadIcns(byte[] file)
    {
        Assert.Equal("icns", Encoding.ASCII.GetString(file, 0, 4));
        Assert.Equal((uint)file.Length, BinaryPrimitives.ReadUInt32BigEndian(file.AsSpan(4)));
        var entries = new List<(string Type, byte[] Data)>();
        var at = 8;
        while (at < file.Length)
        {
            var length = (int)BinaryPrimitives.ReadUInt32BigEndian(file.AsSpan(at + 4));
            Assert.InRange(length, 8, file.Length - at);
            entries.Add((Encoding.ASCII.GetString(file, at, 4), file[(at + 8)..(at + length)]));
            at += length;
        }
        return entries;
    }

    /// <summary>A PNG with 8 bits per channel and an alpha channel, the kind icons hold.</summary>
    private static void AssertRgba8(byte[] png)
    {
        Assert.Equal(0x8950_4E47u, BinaryPrimitives.ReadUInt32BigEndian(png));
        Assert.Equal(8, png[24]);   // bit depth
        Assert.Equal(6, png[25]);   // colour type: RGB with alpha
    }

    /// <summary>
    /// The 256 px picture of a <see cref="Picture"/> twice as wide as high: centred on the square with
    /// see-through bands above and below, not stretched to fill it.
    /// </summary>
    private static void AssertPadded256(byte[] png)
    {
        using var img = new MagickImage(png, MagickFormat.Png);
        Assert.Equal(256u, img.Width);
        Assert.Equal(256u, img.Height);
        Assert.Equal(0, img.GetPixels().GetPixel(64, 20).ToColor()!.A);     // the band above
        Assert.Equal(0, img.GetPixels().GetPixel(64, 235).ToColor()!.A);    // the band below
        var red = img.GetPixels().GetPixel(64, 128).ToColor()!;            // the red square
        Assert.True(red.A > 250 && red.R > 250 && red.G < 5, $"{red}");
        Assert.Equal(0, img.GetPixels().GetPixel(192, 128).ToColor()!.A);   // the see-through right half
    }

    [Fact]
    public void SizesGoUpToThePictures()
    {
        Assert.Equal([16, 32, 48, 256], Icon.Sizes(Icon.IcoSizes, 4000));
        Assert.Equal([16, 32, 48, 256], Icon.Sizes(Icon.IcoSizes, 256));
        Assert.Equal([16, 32, 48], Icon.Sizes(Icon.IcoSizes, 255));
        Assert.Equal([16, 32, 64, 128, 256, 512, 1024], Icon.Sizes(Icon.IcnsSizes, 1024));
        Assert.Equal([16, 32, 64, 128, 256, 512], Icon.Sizes(Icon.IcnsSizes, 1023));
        Assert.Equal([16, 32], Icon.Sizes(Icon.IcnsSizes, 40));
        // Smaller than the smallest size: that one, scaled up.
        Assert.Equal([16], Icon.Sizes(Icon.IcoSizes, 15));
        Assert.Equal([16], Icon.Sizes(Icon.IcnsSizes, 1));
    }

    [Fact]
    public void IcnsPutsEachPngInItsSlotsInOrder()
    {
        byte[] small = [1, 2, 3], twice = [4, 5], large = [6];
        var file = Icon.Icns(new Dictionary<int, byte[]> { [1024] = large, [32] = twice, [16] = small });
        Assert.Equal("icns", Encoding.ASCII.GetString(file, 0, 4));
        Assert.Equal(8 + (8 + 3) + (8 + 2) + (8 + 1) + (8 + 2), file.Length);
        Assert.Equal((uint)file.Length, BinaryPrimitives.ReadUInt32BigEndian(file.AsSpan(4)));
        // Each entry: its type, then its length counting these 8 bytes, then the PNG.
        Assert.Equal("icp4", Encoding.ASCII.GetString(file, 8, 4));
        Assert.Equal(11u, BinaryPrimitives.ReadUInt32BigEndian(file.AsSpan(12)));
        Assert.Equal(small, file[16..19]);

        var entries = ReadIcns(file);
        // 32 px is both the 32 px picture and the 16 px one on a Retina screen.
        Assert.Equal(["icp4", "icp5", "ic10", "ic11"], entries.Select(e => e.Type));
        Assert.Equal(small, entries[0].Data);
        Assert.Equal(twice, entries[1].Data);
        Assert.Equal(large, entries[2].Data);
        Assert.Equal(twice, entries[3].Data);
    }

    [Fact]
    public async Task IcoFromAWidePicture()
    {
        var out_ = await Run(Picture(400, 200), "ico");
        Assert.Equal(Path.Combine(dir, "picture 400x200.ico"), out_);
        var frames = ReadIco(File.ReadAllBytes(out_));
        Assert.Equal([16, 32, 48, 256], frames.Select(f => f.Size).Order());
        foreach (var (size, data) in frames)
        {
            if (size == 256)
            {
                AssertRgba8(data);
                continue;
            }
            // A bitmap: its header, the width, and 32 bits a pixel, so with transparency.
            Assert.Equal(40u, BinaryPrimitives.ReadUInt32LittleEndian(data));
            Assert.Equal(size, BinaryPrimitives.ReadInt32LittleEndian(data.AsSpan(4)));
            Assert.Equal(32, BinaryPrimitives.ReadUInt16LittleEndian(data.AsSpan(14)));
        }
        AssertPadded256(frames.Single(f => f.Size == 256).Data);

        // ImageMagick reads it back too.
        using var read = new MagickImageCollection(out_);
        Assert.Equal([16, 32, 48, 256], read.Select(f => (int)f.Width).Order());
        Assert.All(read, f => Assert.Equal(f.Width, f.Height));
        Assert.All(read, f => Assert.True(f.HasAlpha));
    }

    [Fact]
    public async Task IcnsFromAWidePicture()
    {
        // The image settings don't apply to icons, even when they're given (CONVERT_SETTINGS).
        var out_ = await Run(Picture(400, 200), "icns", new ConvSettings { MaxSize = 64, ImageQuality = 0.3 });
        Assert.Equal(Path.Combine(dir, "picture 400x200.icns"), out_);
        var entries = ReadIcns(File.ReadAllBytes(out_));
        Assert.Equal(["icp4", "icp5", "ic07", "ic08", "ic11", "ic12", "ic13"], entries.Select(e => e.Type));
        foreach (var (type, data) in entries)
        {
            AssertRgba8(data);
            using var img = new MagickImage(data, MagickFormat.Png);
            var size = (uint)Icon.IcnsSlots.Single(slot => slot.Type == type).Size;
            Assert.Equal(size, img.Width);
            Assert.Equal(size, img.Height);
        }
        // An "@2x" slot holds the same PNG as the slot of its size.
        Assert.Equal(entries.Single(e => e.Type == "ic08").Data, entries.Single(e => e.Type == "ic13").Data);
        AssertPadded256(entries.Single(e => e.Type == "ic08").Data);
    }

    [Fact]
    public async Task ASmallPictureIsNotBlownUp()
    {
        var small = Picture(40, 20);
        Assert.Equal([16, 32], ReadIco(File.ReadAllBytes(await Run(small, "ico"))).Select(f => f.Size).Order());
        Assert.Equal(["icp4", "icp5", "ic11"], ReadIcns(File.ReadAllBytes(await Run(small, "icns"))).Select(e => e.Type));
        // Smaller than the smallest size: that size alone, scaled up.
        var tiny = Picture(10, 5);
        Assert.Equal([16], ReadIco(File.ReadAllBytes(await Run(tiny, "ico"))).Select(f => f.Size));
        Assert.Equal(["icp4"], ReadIcns(File.ReadAllBytes(await Run(tiny, "icns"))).Select(e => e.Type));
    }

    [Fact]
    public async Task ADrawingHasEverySize()
    {
        // 8 by 4 pixels as it stands, but a drawing is drawn as big as the largest size.
        var svg = Path.Combine(dir, "drawing.svg");
        File.WriteAllText(svg, """<svg xmlns="http://www.w3.org/2000/svg" width="8" height="4"><rect width="8" height="4" fill="red"/></svg>""");
        var entries = ReadIcns(File.ReadAllBytes(await Run(svg, "icns")));
        Assert.Equal(Icon.IcnsSlots.Select(slot => slot.Type), entries.Select(e => e.Type));
        using var largest = new MagickImage(entries.Single(e => e.Type == "ic10").Data, MagickFormat.Png);
        Assert.Equal(1024u, largest.Width);
        Assert.Equal(0, largest.GetPixels().GetPixel(512, 100).ToColor()!.A);     // the band above
        Assert.InRange(largest.GetPixels().GetPixel(512, 512).ToColor()!.A, 251, 255);   // the drawing
        Assert.Equal([16, 32, 48, 256], ReadIco(File.ReadAllBytes(await Run(svg, "ico"))).Select(f => f.Size).Order());
    }

    [Fact]
    public void OfferedForPicturesAfterBmpWithoutSettings()
    {
        var images = Targets.Groups(new HashSet<MediaKind> { MediaKind.Image }).Single().Targets;
        Assert.Equal(["bmp", "ico", "icns", "pdf-img"], images.Select(t => t.Id).SkipWhile(id => id != "bmp"));
        var ico = Targets.ById("ico")!;
        var icns = Targets.ById("icns")!;
        Assert.Equal(("ICO (icon, favicon)", "ico"), (ico.Label, ico.Ext));
        Assert.Equal(("ICNS (Mac icon)", "icns"), (icns.Label, icns.Ext));
        // Nothing under "Advanced": an icon has its own sizes and no quality.
        Assert.False(ico.HasSettings);
        Assert.False(icns.HasSettings);
        Assert.True(Targets.ById("png")!.HasSettings);
    }
}
