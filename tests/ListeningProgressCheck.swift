import Foundation

@main
struct ListeningProgressCheck {
    static func main() throws {
        let suite = UUID().uuidString
        let defaults = UserDefaults(suiteName: suite)!
        defer { defaults.removePersistentDomain(forName: suite) }
        let old = SavedRecord(id: UUID(), title: "A", jsonName: "transcript.json", audioName: "audio.mp3",
                              addedAt: Date(), cloudFolder: "BBC-6ME-261119")
        let refreshed = SavedRecord(id: UUID(), title: "A", jsonName: old.jsonName, audioName: old.audioName,
                                    addedAt: Date(), cloudFolder: "转写资料/BBC-6ME-261119")
        let next = SavedRecord(id: UUID(), title: "B", jsonName: old.jsonName, audioName: old.audioName,
                               addedAt: Date(timeIntervalSince1970: 0), bbcEpisodeID: "261126")
        let realEasy = SavedRecord(id: UUID(), title: "Tea", jsonName: old.jsonName, audioName: old.audioName,
                                   addedAt: Date(), cloudFolder: "转写资料/BBC-REE-261119",
                                   bbcEpisodeID: "261119", bbcProgrammeSlug: "real-easy-english")
        struct LegacyProgress: Encodable { let record: SavedRecord; let position: Double }
        defaults.set(try JSONEncoder().encode(LegacyProgress(record: old, position: 20)),
                     forKey: "lastListeningProgress")
        var library = ListeningProgressLibrary(defaults: defaults)
        precondition(library.resumePosition(for: refreshed) == 20)
        precondition(library.resumePosition(for: next) == nil)
        precondition(old.isSameRecording(as: refreshed))
        precondition(old.isBBC && next.isBBC)
        precondition(old.bbcProgramme == .sixMinuteEnglish && realEasy.bbcProgramme == .realEasyEnglish)
        precondition(realEasy.publishedDate == old.publishedDate)
        precondition(!old.isSameRecording(as: realEasy) && library.entry(for: realEasy) == nil)
        precondition(SavedRecord.newestEpisodesFirst([old, next]).map(\.title) == ["B", "A"])

        library.save(for: refreshed, position: 86)
        library.save(for: next, position: 43)
        library = ListeningProgressLibrary(defaults: defaults)
        precondition(library.resumePosition(for: refreshed) == 86)
        precondition(library.resumePosition(for: next) == 43)
        precondition(library.mostRecentUnfinished(in: [refreshed, next]) == next)
        library.save(for: next, position: 390, completed: true)
        library = ListeningProgressLibrary(defaults: defaults)
        precondition(library.entry(for: next)?.completed == true)
        precondition(library.resumePosition(for: next) == nil)
        precondition(library.mostRecentUnfinished(in: [refreshed, next]) == refreshed)
        library.save(for: next, position: 0)
        precondition(library.resumePosition(for: next) == 0)
        precondition(library.entry(for: next)?.completed == false)

        let previous = library.entry(for: refreshed)!
        let rewind = ListeningProgressLibrary.Entry(position: 15, completed: false,
                                                    updatedAt: previous.updatedAt.addingTimeInterval(1))
        library.mergeCloudEntries([refreshed.storageKey: rewind, next.storageKey: rewind])
        precondition(library.resumePosition(for: refreshed) == 15)
        precondition(library.resumePosition(for: next) == 0)
        precondition(library.cloudEntries[next.storageKey] == nil)
        precondition(library.mostRecentUnfinished(in: [refreshed, next]) == refreshed)
        library.mergeCloudEntries([refreshed.storageKey: previous])
        precondition(library.resumePosition(for: refreshed) == 15)
        let finished = ListeningProgressLibrary.Entry(position: 360, completed: true,
                                                       updatedAt: rewind.updatedAt.addingTimeInterval(1))
        library.mergeCloudEntries([refreshed.storageKey: finished])
        library = ListeningProgressLibrary(defaults: defaults)
        precondition(library.entry(for: refreshed)?.completed == true)
        precondition(library.resumePosition(for: refreshed) == nil)
        var replacement = refreshed
        replacement.transcriptRevision = "new-version"
        precondition(replacement.recordingKey == refreshed.recordingKey)
        precondition(library.entry(for: replacement) == nil)
        library.mergeCloudEntries([refreshed.storageKey: finished])
        precondition(library.entry(for: replacement) == nil)
        library.save(for: replacement, position: 5)
        precondition(library.resumePosition(for: replacement) == 5)
        precondition(library.entry(for: refreshed)?.completed == true)
        print("Listening progress checks passed, including cloud rewind, completion, and local-only records.")
    }
}
