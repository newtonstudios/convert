import Foundation

/// Writes a conversion's result without ever replacing or removing somebody else's file.
///
/// A name that is free when a conversion starts can be taken by the time it ends: a second
/// conversion of the same file, a download, a sync. So nothing is written under the final name.
/// The work goes into a hidden working file (or folder) in the destination folder, and only the
/// finished result is given a name, with a move that fails when the name is taken instead of
/// replacing what's there. Then the next one is tried: "name.ext", "name 2.ext", …
/// Stopped or failed, the working file is the only thing removed.
enum Output {
    /// A new file next to `input` (or in the fallback folder). `write` gets the working file to fill.
    static func file(
        for input: URL, ext: String, fallback: URL = OutputFolder.fallback, _ write: (URL) throws -> Void
    ) throws -> URL {
        let pending = try Pending(for: input, suffix: "", ext: ext, fallback: fallback)
        do {
            try write(pending.working)
            return try pending.finish()
        } catch {
            pending.discard()
            throw error
        }
    }

    /// `file`, for work that waits on a tool.
    static func file(
        for input: URL, ext: String, fallback: URL = OutputFolder.fallback, _ write: (URL) async throws -> Void
    ) async throws -> URL {
        let pending = try Pending(for: input, suffix: "", ext: ext, fallback: fallback)
        do {
            try await write(pending.working)
            return try pending.finish()
        } catch {
            pending.discard()
            throw error
        }
    }

    /// A new folder next to `input`, for results that are several files (PDF pages, a font collection).
    /// `fill` gets the working folder, already created.
    static func folder(
        for input: URL, suffix: String, fallback: URL = OutputFolder.fallback, _ fill: (URL) throws -> Void
    ) throws -> URL {
        let pending = try Pending(for: input, suffix: suffix, ext: nil, fallback: fallback)
        do {
            try FileManager.default.createDirectory(at: pending.working, withIntermediateDirectories: false)
            try fill(pending.working)
            return try pending.finish()
        } catch {
            pending.discard()
            throw error
        }
    }

    // MARK: Working files

    private static let workingPrefix = ".convert-"

    /// One result on its way to a name.
    private struct Pending {
        let directory: URL
        let base: String
        /// Nil for a folder.
        let ext: String?
        let working: URL

        init(for input: URL, suffix: String, ext: String?, fallback: URL) throws {
            directory = try OutputFolder.directory(for: input, fallback: fallback)
            base = input.deletingPathExtension().lastPathComponent + suffix
            self.ext = ext
            Output.removeLeftovers(in: directory)
            // The extension stays: ffmpeg and textutil choose the format by it.
            let name = Output.workingPrefix + UUID().uuidString.replacingOccurrences(of: "-", with: "").lowercased()
            let url = directory.appendingPathComponent(name, isDirectory: ext == nil)
            working = ext.map { url.appendingPathExtension($0) } ?? url
        }

        private func candidate(_ n: Int) -> URL {
            let name = n == 1 ? base : "\(base) \(n)"
            let url = directory.appendingPathComponent(name, isDirectory: ext == nil)
            return ext.map { url.appendingPathExtension($0) } ?? url
        }

        /// Gives the finished result the first free name.
        func finish() throws -> URL {
            guard FileManager.default.fileExists(atPath: working.path) else {
                throw ConvertError("Nothing was written")
            }
            var n = 1
            while true {
                let url = candidate(n)
                if try Output.move(working, to: url, isFolder: ext == nil) { return url }
                n += 1
            }
        }

        func discard() { try? FileManager.default.removeItem(at: working) }
    }

    // MARK: Moving into place

    /// How a finished result is moved to its name. All three fail when the name is taken.
    enum Move: CaseIterable {
        /// One step, on the disks that can do it (APFS, HFS+).
        case exclusiveRename
        /// A second name for the same file, then the working name is dropped. Files only.
        case hardLink
        /// For disks that can do neither (FAT, exFAT, some file servers): an empty file or folder
        /// takes the name first, which fails if it's taken, and the result then replaces that
        /// placeholder, which is ours.
        case placeholder
    }

    /// Moves `working` to `destination` unless that name is taken. Returns false if it is.
    static func move(_ working: URL, to destination: URL, isFolder: Bool, using moves: [Move] = Move.allCases) throws
        -> Bool
    {
        let from = working.path
        let to = destination.path
        var failure = ENOTSUP
        for how in moves where !(isFolder && how == .hardLink) {
            switch how {
            case .exclusiveRename:
                if renamex_np(from, to, UInt32(RENAME_EXCL)) == 0 { return true }
                failure = errno
            case .hardLink:
                if link(from, to) == 0 {
                    unlink(from)
                    return true
                }
                failure = errno
            case .placeholder:
                let fd = isFolder ? mkdir(to, 0o755) : open(to, O_CREAT | O_EXCL | O_WRONLY, 0o644)
                failure = errno
                guard fd >= 0 else { break }
                if !isFolder { close(fd) }
                if rename(from, to) == 0 { return true }
                failure = errno
                _ = isFolder ? rmdir(to) : unlink(to)
                throw saveError(destination, failure)
            }
            // Taken: the caller tries the next name. Anything else: this disk can't move that way.
            if failure == EEXIST { return false }
        }
        throw saveError(destination, failure)
    }

    private static func saveError(_ destination: URL, _ code: Int32) -> ConvertError {
        ConvertError(
            "Couldn't save to “\(OutputFolder.name(of: destination.deletingLastPathComponent()))”: "
                + String(cString: strerror(code)))
    }

    // MARK: Leftovers

    private static let swept = SweptFolders()

    /// A working file is removed when its conversion ends, but not if Convert was ended first (a
    /// crash, Force Quit, the power going). It's hidden, so nobody would find it; the next
    /// conversion into the same folder removes any that are older than a day. No conversion takes
    /// that long, and only names Convert makes itself are touched: the prefix and 32 hex digits.
    static func removeLeftovers(in folder: URL, olderThan age: TimeInterval = 86_400, always: Bool = false) {
        guard swept.insert(folder.standardizedFileURL.path) || always else { return }
        let names = (try? FileManager.default.contentsOfDirectory(atPath: folder.path)) ?? []
        for name in names where isWorkingName(name) {
            let url = folder.appendingPathComponent(name)
            let modified = (try? url.resourceValues(forKeys: [.contentModificationDateKey]))?.contentModificationDate
            if let modified, Date().timeIntervalSince(modified) > age {
                try? FileManager.default.removeItem(at: url)
            }
        }
    }

    static func isWorkingName(_ name: String) -> Bool {
        guard name.hasPrefix(workingPrefix) else { return false }
        let id = name.dropFirst(workingPrefix.count).prefix { $0 != "." }
        return id.count == 32 && id.allSatisfy { $0.isHexDigit && !$0.isUppercase }
    }

    /// The folders already checked for leftovers since Convert started.
    private final class SweptFolders: @unchecked Sendable {
        private var paths = Set<String>()
        private let lock = NSLock()
        func insert(_ path: String) -> Bool { lock.withLock { paths.insert(path).inserted } }
    }
}
