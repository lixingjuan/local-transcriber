import Foundation

// Run against the temporary recording prepared by test_cloud_marks.py.
@main
struct TranscriptMarksCheck {
    static func main() throws {
        let folder = URL(fileURLWithPath: CommandLine.arguments[1])
        let phone = UUID(), tablet = UUID()
        func sync(_ state: TranscriptMarks, _ id: UUID) throws -> TranscriptMarks {
            try state.synchronize(folder: folder, fingerprint: "test", device: id)
        }
        let directory = folder.appendingPathComponent("标记/test")
        let initialFiles = try FileManager.default.contentsOfDirectory(atPath: directory.path)
        let listing = try TranscriptMarks().readingSharedMarks(folder: folder, fingerprint: "test")
        precondition(listing.visible.count == 1 && listing.visible[0].count == 2)
        let filesAfterListing = try FileManager.default.contentsOfDirectory(atPath: directory.path)
        precondition(Set(filesAfterListing) == Set(initialFiles))
        let mac = try sync(TranscriptMarks(), phone)
        precondition(mac.visible.count == 1 && mac.visible[0].count == 2)
        let first = mac.visible[0][0]
        precondition(first.range(in: "🎧 listen") == NSRange(location: 3, length: 6))
        precondition(first.range(in: "🎧 change") == nil)
        var offline = mac
        let part = MarkPart(time: 1000, type: .translation, start: 1, text: "听力")
        offline.add(part)
        var edited = mac
        edited.add(first)
        precondition(edited == mac)
        edited.remove(mac.visible[0])
        edited.add(part)
        _ = try sync(edited, phone)
        let reunited = try sync(offline, tablet)
        precondition(reunited.visible == [[part]])
        var next = reunited
        next.remove([part])
        next.add(part)
        let final = try sync(next, phone)
        precondition(final.visible == [[part]] && final.marks.count == 1 && final.deleted.count == 3)
    }
}
