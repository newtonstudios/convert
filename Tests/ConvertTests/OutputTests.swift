import Foundation
import Testing

@testable import Convert

/// A name that's free when a conversion starts can be taken by the time it ends. Whatever took it
/// stays exactly as it was: never replaced, and never removed by a conversion that failed or was stopped.
final class OutputTests {
    private let dir: URL
    private let input: URL

    init() throws {
        dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: false)
        input = dir.appendingPathComponent("song.wav")
        try Data("original".utf8).write(to: input)
    }

    deinit {
        try? FileManager.default.removeItem(at: dir)
    }

    private var contents: [String] {
        (try? FileManager.default.contentsOfDirectory(atPath: dir.path).sorted()) ?? []
    }

    private func text(_ name: String) throws -> String {
        try String(contentsOf: dir.appendingPathComponent(name), encoding: .utf8)
    }

    private func write(_ text: String, to url: URL) throws { try Data(text.utf8).write(to: url) }

    private struct Failure: Error {}

    // MARK: Files

    @Test func nothingHasTheFinalNameUntilTheWorkIsDone() throws {
        let out = try Output.file(for: input, ext: "mp3") { file in
            #expect(file.deletingLastPathComponent().path == dir.path)
            #expect(file.lastPathComponent.hasPrefix("."))
            #expect(file.pathExtension == "mp3")
            #expect(!FileManager.default.fileExists(atPath: dir.appendingPathComponent("song.mp3").path))
            try write("converted", to: file)
        }
        #expect(out.lastPathComponent == "song.mp3")
        #expect(contents == ["song.mp3", "song.wav"])
    }

    @Test func aNameTakenMeanwhileIsKeptAndTheNextOneUsed() throws {
        // What a second conversion of the same file does: its output appears while this one is busy.
        let out = try Output.file(for: input, ext: "mp3") { file in
            try write("somebody else's", to: dir.appendingPathComponent("song.mp3"))
            try write("converted", to: file)
        }
        #expect(out.lastPathComponent == "song 2.mp3")
        #expect(try text("song.mp3") == "somebody else's")
        #expect(try text("song 2.mp3") == "converted")
        #expect(contents == ["song 2.mp3", "song.mp3", "song.wav"])
    }

    @Test func aFailedConversionRemovesOnlyItsOwnWorkingFile() throws {
        #expect(throws: Failure.self) {
            try Output.file(for: input, ext: "mp3") { file in
                try write("half", to: file)
                try write("somebody else's", to: dir.appendingPathComponent("song.mp3"))
                throw Failure()
            }
        }
        #expect(try text("song.mp3") == "somebody else's")
        #expect(contents == ["song.mp3", "song.wav"])
    }

    @Test func aStoppedToolLeavesTheOtherFileAlone() async throws {
        let runner = Runner()
        await #expect(throws: StoppedError.self) {
            try await Output.file(for: self.input, ext: "mp3") { file in
                try self.write("half", to: file)
                try self.write("somebody else's", to: self.dir.appendingPathComponent("song.mp3"))
                runner.cancel()
                try await runner.run("/bin/sleep", ["30"], duration: 0) { _ in }
            }
        }
        #expect(try text("song.mp3") == "somebody else's")
        #expect(contents == ["song.mp3", "song.wav"])
    }

    @Test func conversionsAtTheSameTimeEachGetTheirOwnName() async throws {
        let outputs = try await withThrowingTaskGroup(of: URL.self) { group in
            for i in 0..<24 {
                group.addTask {
                    try Output.file(for: self.input, ext: "mp3") { try self.write("\(i)", to: $0) }
                }
            }
            return try await group.reduce(into: [URL]()) { $0.append($1) }
        }
        #expect(Set(outputs.map(\.lastPathComponent)).count == 24)
        // Every one of them is there, with what its own conversion wrote.
        #expect(Set(try outputs.map { try String(contentsOf: $0, encoding: .utf8) }) == Set((0..<24).map(String.init)))
        #expect(contents.count == 25)
    }

    @Test func aToolThatWritesNothingIsAnError() throws {
        #expect(throws: ConvertError.self) { try Output.file(for: input, ext: "mp3") { _ in } }
        #expect(contents == ["song.wav"])
    }

    // MARK: Folders

    @Test func aFolderNameTakenMeanwhileIsKeptToo() throws {
        let taken = dir.appendingPathComponent("song pages")
        let out = try Output.folder(for: input, suffix: " pages") { folder in
            try write("page", to: folder.appendingPathComponent("page 1.png"))
            try FileManager.default.createDirectory(at: taken, withIntermediateDirectories: false)
            try write("somebody else's", to: taken.appendingPathComponent("page 1.png"))
        }
        #expect(out.lastPathComponent == "song pages 2")
        #expect(try text("song pages/page 1.png") == "somebody else's")
        #expect(try text("song pages 2/page 1.png") == "page")
    }

    @Test func aFailedFolderRemovesOnlyItsOwnWorkingFolder() throws {
        let taken = dir.appendingPathComponent("song pages")
        #expect(throws: Failure.self) {
            try Output.folder(for: input, suffix: " pages") { folder in
                try write("page", to: folder.appendingPathComponent("page 1.png"))
                try FileManager.default.createDirectory(at: taken, withIntermediateDirectories: false)
                throw Failure()
            }
        }
        #expect(contents == ["song pages", "song.wav"])
    }

    // MARK: Moving into place

    /// Every way of moving a result to its name, also the ones for disks that can't rename exclusively.
    @Test(arguments: Output.Move.allCases)
    func everyMoveRefusesATakenName(_ how: Output.Move) throws {
        let working = dir.appendingPathComponent("working")
        let destination = dir.appendingPathComponent("song.mp3")
        try write("converted", to: working)
        try write("somebody else's", to: destination)
        #expect(try !Output.move(working, to: destination, isFolder: false, using: [how]))
        #expect(try text("song.mp3") == "somebody else's")
        #expect(try text("working") == "converted")

        try FileManager.default.removeItem(at: destination)
        #expect(try Output.move(working, to: destination, isFolder: false, using: [how]))
        #expect(try text("song.mp3") == "converted")
        #expect(contents == ["song.mp3", "song.wav"])
    }

    @Test(arguments: [Output.Move.exclusiveRename, .placeholder])
    func everyFolderMoveRefusesATakenName(_ how: Output.Move) throws {
        let working = dir.appendingPathComponent("working")
        let destination = dir.appendingPathComponent("song pages")
        for folder in [working, destination] {
            try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: false)
        }
        try write("page", to: working.appendingPathComponent("page 1.png"))
        #expect(try !Output.move(working, to: destination, isFolder: true, using: [how]))
        #expect(try FileManager.default.contentsOfDirectory(atPath: destination.path).isEmpty)

        try FileManager.default.removeItem(at: destination)
        #expect(try Output.move(working, to: destination, isFolder: true, using: [how]))
        #expect(try text("song pages/page 1.png") == "page")
        #expect(contents == ["song pages", "song.wav"])
    }

    // MARK: Leftovers

    @Test func oldWorkingFilesAreRemovedAndNothingElse() throws {
        let old = Date(timeIntervalSinceNow: -3 * 86_400)
        let leftover = ".convert-0123456789abcdef0123456789abcdef.mp4"
        let leftoverFolder = ".convert-fedcba9876543210fedcba9876543210"
        let lookalikes = [".convert-notes.txt", ".convert-AAAABBBBCCCCDDDDEEEEFFFF00001111.mp4", "convert-old.mp4"]
        for name in [leftover] + lookalikes { try write("x", to: dir.appendingPathComponent(name)) }
        try FileManager.default.createDirectory(
            at: dir.appendingPathComponent(leftoverFolder), withIntermediateDirectories: false)
        let recent = ".convert-00000000000000000000000000000000.mp4"
        try write("still being written", to: dir.appendingPathComponent(recent))
        for name in [leftover, leftoverFolder] + lookalikes + ["song.wav"] {
            try FileManager.default.setAttributes(
                [.modificationDate: old], ofItemAtPath: dir.appendingPathComponent(name).path)
        }

        Output.removeLeftovers(in: dir, always: true)
        #expect(contents == ([recent, "song.wav"] + lookalikes).sorted())
    }
}
