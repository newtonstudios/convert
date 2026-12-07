import CoreGraphics
import Foundation
import ImageIO
import UniformTypeIdentifiers

/// Icons: ICO (Windows programs, and the favicon of a website) and ICNS (Mac apps).
///
/// An icon file holds the same picture at several fixed sizes, each of them square. So the picture
/// is centred on a transparent square (padded, never cropped or stretched) and scaled to every size
/// the format has, up to the picture's own: a small picture isn't blown up to fill the big ones.
enum Icon {
    static let icoSizes = [16, 32, 48, 256]
    static let icnsSizes = [16, 32, 64, 128, 256, 512, 1024]

    static func sizes(for t: Target) -> [Int] { t.id == "icns" ? icnsSizes : icoSizes }

    /// The sizes that go into the file for a picture whose longer side is `longest` pixels.
    /// A picture smaller than the smallest size still gets that one.
    static func sizes(_ all: [Int], fitting longest: Int) -> [Int] {
        let fitting = all.filter { $0 <= longest }
        return fitting.isEmpty ? Array(all.prefix(1)) : fitting
    }

    /// Writes the icon. `picture` returns the picture with its longer side scaled to the given size
    /// (or its own size, if that's smaller).
    static func write(_ t: Target, to out: URL, longest: Int, picture: (Int) throws -> CGImage) throws {
        let images = try sizes(sizes(for: t), fitting: longest).map { (size: $0, image: try square(picture($0), $0)) }
        if t.id == "icns" {
            let pngs = try images.map { (size: $0.size, png: try png($0.image)) }
            try icns(pngs).write(to: out)
            return
        }
        // ImageIO stores the 256 px picture as PNG and the smaller ones as bitmaps, which is what
        // Windows and browsers expect.
        guard
            let dest = CGImageDestinationCreateWithURL(out as CFURL, "com.microsoft.ico" as CFString, images.count, nil)
        else { throw ConvertError("This Mac can't write \(t.label)") }
        for entry in images.reversed() { CGImageDestinationAddImage(dest, entry.image, nil) }
        guard CGImageDestinationFinalize(dest) else {
            try? FileManager.default.removeItem(at: out)
            throw ConvertError("Couldn't write \(t.label)")
        }
    }

    /// The picture centred on a transparent square, scaled to fit it.
    static func square(_ image: CGImage, _ size: Int) throws -> CGImage {
        guard
            let space = CGColorSpace(name: CGColorSpace.sRGB),
            let ctx = CGContext(
                data: nil, width: size, height: size, bitsPerComponent: 8, bytesPerRow: 0, space: space,
                bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)
        else { throw ConvertError("Couldn't draw the icon") }
        let scale = Double(size) / Double(max(image.width, image.height))
        let w = Double(image.width) * scale
        let h = Double(image.height) * scale
        ctx.interpolationQuality = .high
        ctx.draw(image, in: CGRect(x: (Double(size) - w) / 2, y: (Double(size) - h) / 2, width: w, height: h))
        guard let out = ctx.makeImage() else { throw ConvertError("Couldn't draw the icon") }
        return out
    }

    private static func png(_ image: CGImage) throws -> Data {
        let data = NSMutableData()
        guard let dest = CGImageDestinationCreateWithData(data, UTType.png.identifier as CFString, 1, nil) else {
            throw ConvertError("Couldn't write the icon")
        }
        CGImageDestinationAddImage(dest, image, nil)
        guard CGImageDestinationFinalize(dest) else { throw ConvertError("Couldn't write the icon") }
        return data as Data
    }

    /// The slots of an ICNS file, in the order they're written, and the pixel size each one holds.
    /// The last four are the "@2x" versions (a 16-point icon on a Retina screen is 32 pixels), so
    /// most sizes sit in two slots. macOS doesn't write ICNS files with a 1024 px picture itself,
    /// which is why Convert does: the file is a list of PNGs with a name and a length each.
    static let icnsSlots: [(type: String, size: Int)] = [
        ("icp4", 16), ("icp5", 32), ("ic07", 128), ("ic08", 256), ("ic09", 512), ("ic10", 1024),
        ("ic11", 32), ("ic12", 64), ("ic13", 256), ("ic14", 512),
    ]

    static func icns(_ pngs: [(size: Int, png: Data)]) -> Data {
        func bigEndian(_ n: Int) -> Data { withUnsafeBytes(of: UInt32(n).bigEndian) { Data($0) } }
        var entries = Data()
        for slot in icnsSlots {
            guard let png = pngs.first(where: { $0.size == slot.size })?.png else { continue }
            entries += Data(slot.type.utf8) + bigEndian(png.count + 8) + png
        }
        return Data("icns".utf8) + bigEndian(entries.count + 8) + entries
    }
}
