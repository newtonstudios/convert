import CoreGraphics
import Foundation
import ImageIO
import Testing

@testable import Convert

/// ICO and ICNS: one picture at the sizes the format holds, each on a transparent square.
final class IconTests {
    private let dir: URL

    init() throws {
        dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: false)
    }

    deinit {
        try? FileManager.default.removeItem(at: dir)
    }

    /// An opaque red picture of the given size.
    private func makePNG(_ name: String, width: Int, height: Int) throws -> URL {
        let space = try #require(CGColorSpace(name: CGColorSpace.sRGB))
        let context = try #require(
            CGContext(
                data: nil, width: width, height: height, bitsPerComponent: 8, bytesPerRow: 0, space: space,
                bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue))
        context.setFillColor(CGColor(red: 1, green: 0, blue: 0, alpha: 1))
        context.fill(CGRect(x: 0, y: 0, width: width, height: height))
        let url = dir.appendingPathComponent(name)
        try ImageConv.write(try #require(context.makeImage()), to: url, type: .png, label: "PNG", props: [:])
        return url
    }

    private func convert(_ input: URL, to id: String) throws -> URL {
        try ImageConv.convert(input, try #require(Targets.byID(id)), ConvSettings(), runner: Runner())
    }

    /// The pixel widths of the pictures in a file, as macOS reads them, smallest first.
    private func sizes(in url: URL) throws -> [Int] {
        let source = try #require(CGImageSourceCreateWithURL(url as CFURL, nil))
        return (0..<CGImageSourceGetCount(source)).compactMap { i in
            let props = CGImageSourceCopyPropertiesAtIndex(source, i, nil) as? [CFString: Any]
            #expect(props?[kCGImagePropertyPixelWidth] as? Int == props?[kCGImagePropertyPixelHeight] as? Int)
            return props?[kCGImagePropertyPixelWidth] as? Int
        }.sorted()
    }

    /// The alpha of one pixel of the picture `size` pixels wide; x and y from the top left, 0…1.
    private func alpha(in url: URL, size: Int, x: Double, y: Double) throws -> UInt8 {
        let source = try #require(CGImageSourceCreateWithURL(url as CFURL, nil))
        let index = try #require(
            (0..<CGImageSourceGetCount(source)).first { i in
                let props = CGImageSourceCopyPropertiesAtIndex(source, i, nil) as? [CFString: Any]
                return props?[kCGImagePropertyPixelWidth] as? Int == size
            })
        let image = try #require(CGImageSourceCreateImageAtIndex(source, index, nil))
        var pixels = [UInt8](repeating: 0, count: size * size * 4)
        let space = try #require(CGColorSpace(name: CGColorSpace.sRGB))
        let context = try #require(
            CGContext(
                data: &pixels, width: size, height: size, bitsPerComponent: 8, bytesPerRow: size * 4, space: space,
                bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue))
        context.draw(image, in: CGRect(x: 0, y: 0, width: size, height: size))
        let column = min(size - 1, Int(x * Double(size)))
        let row = min(size - 1, Int(y * Double(size)))
        return pixels[(row * size + column) * 4 + 3]
    }

    // MARK: Which sizes

    @Test func sizesBiggerThanThePictureAreLeftOut() {
        #expect(Icon.sizes(Icon.icoSizes, fitting: 2000) == [16, 32, 48, 256])
        #expect(Icon.sizes(Icon.icoSizes, fitting: 256) == [16, 32, 48, 256])
        #expect(Icon.sizes(Icon.icoSizes, fitting: 255) == [16, 32, 48])
        #expect(Icon.sizes(Icon.icnsSizes, fitting: 600) == [16, 32, 64, 128, 256, 512])
        #expect(Icon.sizes(Icon.icnsSizes, fitting: 1024) == [16, 32, 64, 128, 256, 512, 1024])
        // Smaller than the smallest: that one, scaled up, rather than an empty file.
        #expect(Icon.sizes(Icon.icoSizes, fitting: 10) == [16])
        #expect(Icon.sizes(Icon.icnsSizes, fitting: 0) == [16])
    }

    @Test func iconsAreOfferedForImagesAndHaveNoSettings() throws {
        let offered = Targets.groups(for: [.image]).flatMap(\.1).map(\.id)
        #expect(offered.contains("ico") && offered.contains("icns"))
        for id in ["ico", "icns"] {
            let target = try #require(Targets.byID(id))
            #expect(target.isIcon)
            #expect(!target.hasSettings)
        }
        #expect(try #require(Targets.byID("png")).hasSettings)
    }

    // MARK: ICO

    @Test func icoHoldsTheFourSizes() throws {
        let out = try convert(try makePNG("logo.png", width: 600, height: 300), to: "ico")
        #expect(out.lastPathComponent == "logo.ico")
        #expect([UInt8](try Data(contentsOf: out).prefix(4)) == [0, 0, 1, 0])
        #expect(try sizes(in: out) == [16, 32, 48, 256])
    }

    @Test func aWidePictureIsPaddedNotCropped() throws {
        // Twice as wide as high: the middle half of the square is picture, the rest is see-through.
        let out = try convert(try makePNG("wide.png", width: 600, height: 300), to: "ico")
        #expect(try alpha(in: out, size: 256, x: 0.5, y: 0.5) == 255)
        #expect(try alpha(in: out, size: 256, x: 0.02, y: 0.5) == 255)
        #expect(try alpha(in: out, size: 256, x: 0.98, y: 0.5) == 255)
        #expect(try alpha(in: out, size: 256, x: 0.5, y: 0.1) == 0)
        #expect(try alpha(in: out, size: 256, x: 0.5, y: 0.9) == 0)
    }

    @Test func aSmallPictureIsNotBlownUp() throws {
        let out = try convert(try makePNG("small.png", width: 40, height: 20), to: "ico")
        #expect(try sizes(in: out) == [16, 32])
        let tiny = try convert(try makePNG("tiny.png", width: 10, height: 8), to: "ico")
        #expect(try sizes(in: tiny) == [16])
    }

    // MARK: ICNS

    /// The entries of an ICNS file: each one's four-letter type and the width of the PNG in it.
    private func entries(of data: Data) throws -> [(type: String, width: Int)] {
        let bytes = [UInt8](data)
        func number(at i: Int) -> Int { bytes[i..<i + 4].reduce(0) { $0 << 8 | Int($1) } }
        #expect(String(decoding: bytes[0..<4], as: UTF8.self) == "icns")
        #expect(number(at: 4) == bytes.count)
        var found: [(String, Int)] = []
        var offset = 8
        while offset < bytes.count {
            let length = number(at: offset + 4)
            try #require(length >= 8 && offset + length <= bytes.count)
            #expect(Array(bytes[offset + 8..<offset + 16]) == [0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A])
            // A PNG's width is the first number of its header chunk.
            found.append((String(decoding: bytes[offset..<offset + 4], as: UTF8.self), number(at: offset + 24)))
            offset += length
        }
        return found
    }

    @Test func icnsHoldsEverySizeUpTo1024() throws {
        let out = try convert(try makePNG("app.png", width: 1024, height: 1024), to: "icns")
        #expect(out.lastPathComponent == "app.icns")
        let found = try entries(of: try Data(contentsOf: out))
        #expect(found.map(\.type) == ["icp4", "icp5", "ic07", "ic08", "ic09", "ic10", "ic11", "ic12", "ic13", "ic14"])
        #expect(found.map(\.width) == [16, 32, 128, 256, 512, 1024, 32, 64, 256, 512])
        // macOS reads every one of them back.
        #expect(try sizes(in: out) == [16, 32, 32, 64, 128, 256, 256, 512, 512, 1024])
    }

    @Test func icnsLeavesOutSizesBiggerThanThePicture() throws {
        let out = try convert(try makePNG("mid.png", width: 300, height: 200), to: "icns")
        let found = try entries(of: try Data(contentsOf: out))
        #expect(found.map(\.type) == ["icp4", "icp5", "ic07", "ic08", "ic11", "ic12", "ic13"])
        #expect(try alpha(in: out, size: 128, x: 0.5, y: 0.5) == 255)
        #expect(try alpha(in: out, size: 128, x: 0.5, y: 0.05) == 0)
    }

    @Test func icnsEntriesAreWrittenInSlotOrderWithTheirLengths() {
        let small = Data([1, 2, 3])
        let large = Data([4, 5, 6, 7, 8])
        let file = [UInt8](Icon.icns([(size: 32, png: small), (size: 16, png: large)]))
        // "icns", the file's length, then icp4 (16), icp5 (32) and the 32 px picture again as ic11.
        let expected: [UInt8] =
            Array("icns".utf8) + [0, 0, 0, 43]
            + Array("icp4".utf8) + [0, 0, 0, 13] + [4, 5, 6, 7, 8]
            + Array("icp5".utf8) + [0, 0, 0, 11] + [1, 2, 3]
            + Array("ic11".utf8) + [0, 0, 0, 11] + [1, 2, 3]
        #expect(file == expected)
    }

    // MARK: Drawings

    @Test func anSVGHasEverySizeHoweverSmallItSaysItIs() throws {
        let svg = dir.appendingPathComponent("mark.svg")
        try Data(
            #"<svg xmlns="http://www.w3.org/2000/svg" width="24" height="12"><rect width="24" height="12" fill="red"/></svg>"#
                .utf8
        ).write(to: svg)
        let ico = try convert(svg, to: "ico")
        #expect(try sizes(in: ico) == [16, 32, 48, 256])
        #expect(try alpha(in: ico, size: 256, x: 0.5, y: 0.5) == 255)
        #expect(try alpha(in: ico, size: 256, x: 0.5, y: 0.1) == 0)
        let icns = try convert(svg, to: "icns")
        #expect(try entries(of: try Data(contentsOf: icns)).count == 10)
    }

    @Test func aStoppedIconLeavesNoFile() throws {
        let input = try makePNG("logo.png", width: 300, height: 300)
        let runner = Runner()
        runner.cancel()
        for id in ["ico", "icns"] {
            #expect(throws: StoppedError.self) {
                try ImageConv.convert(input, try #require(Targets.byID(id)), ConvSettings(), runner: runner)
            }
        }
        #expect(try FileManager.default.contentsOfDirectory(atPath: dir.path) == ["logo.png"])
    }
}
