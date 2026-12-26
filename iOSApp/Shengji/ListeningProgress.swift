import Foundation

enum BBCProgramme: String, CaseIterable {
    case sixMinuteEnglish = "6-minute-english"
    case realEasyEnglish = "real-easy-english"

    var title: String {
        switch self {
        case .sixMinuteEnglish: "BBC · 6 Minute English"
        case .realEasyEnglish: "BBC · Real Easy English"
        }
    }

    var folderPrefix: String {
        switch self {
        case .sixMinuteEnglish: "BBC-6ME-"
        case .realEasyEnglish: "BBC-REE-"
        }
    }
}

struct SavedRecord: Codable, Identifiable, Hashable {
    let id: UUID
    let title: String
    let jsonName: String
    let audioName: String
    let addedAt: Date
    var cloudFolder: String? = nil
    var hasTranslation: Bool? = nil
    var bbcEpisodeID: String? = nil
    var bbcProgrammeSlug: String? = nil
    var transcriptRevision: String? = nil

    private var cloudFolderName: String? {
        cloudFolder?.split(separator: "/").last.map(String.init)
    }

    var recordingKey: String {
        guard let folder = cloudFolderName else { return id.uuidString }
        // Keep the same identity when refreshing iCloud or moving a legacy folder.
        return ["icloud", folder, jsonName, audioName].joined(separator: "\u{0}")
    }

    var storageKey: String {
        guard cloudFolder != nil, let transcriptRevision, !transcriptRevision.isEmpty else { return recordingKey }
        return recordingKey + "\u{0}" + transcriptRevision
    }

    func isSameRecording(as candidate: SavedRecord) -> Bool {
        storageKey == candidate.storageKey
    }

    private var folderProgramme: BBCProgramme? {
        guard let folder = cloudFolderName else { return nil }
        return BBCProgramme.allCases.first { folder.hasPrefix($0.folderPrefix) }
    }

    var bbcProgramme: BBCProgramme? {
        bbcProgrammeSlug.flatMap(BBCProgramme.init(rawValue:)) ?? folderProgramme
            ?? (bbcEpisodeID != nil ? .sixMinuteEnglish : nil)
    }

    var isBBC: Bool { bbcProgramme != nil }

    var publishedDate: Date? {
        let folderID = folderProgramme.flatMap { programme in
            cloudFolderName.map { String($0.dropFirst(programme.folderPrefix.count)) }
        }
        return [bbcEpisodeID, folderID].compactMap { $0 }.lazy
            .compactMap(Self.parseEpisodeDate).first
    }

    private static func parseEpisodeDate(_ code: String) -> Date? {
        guard code.utf8.count == 6, code.utf8.allSatisfy({ (48...57).contains($0) }) else { return nil }
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.calendar = Calendar(identifier: .gregorian)
        formatter.timeZone = TimeZone(secondsFromGMT: 0)
        formatter.dateFormat = "yyyyMMdd"
        return formatter.date(from: "20" + code)
    }

    static func newestEpisodesFirst(_ records: [Self]) -> [Self] {
        records.map { record in
            (record: record, date: record.publishedDate ?? record.addedAt, key: record.storageKey)
        }.sorted { lhs, rhs in
            if lhs.date != rhs.date { return lhs.date > rhs.date }
            if lhs.record.addedAt != rhs.record.addedAt { return lhs.record.addedAt > rhs.record.addedAt }
            return lhs.key < rhs.key
        }.map(\.record)
    }
}

struct ListeningProgressLibrary {
    struct Entry: Codable, Equatable {
        let position: TimeInterval
        let completed: Bool
        var updatedAt: Date = Date()
    }

    private struct LegacyProgress: Decodable {
        let record: SavedRecord
        let position: TimeInterval
    }

    private let defaults: UserDefaults
    private var entries: [String: Entry]
    private static let key = "listeningProgressByRecording"
    private static let cloudPrefix = "icloud\u{0}"

    init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
        if let data = defaults.data(forKey: Self.key),
           let decoded = try? JSONDecoder().decode([String: Entry].self, from: data) {
            entries = decoded
        } else if let data = defaults.data(forKey: "lastListeningProgress"),
                  let old = try? JSONDecoder().decode(LegacyProgress.self, from: data),
                  old.position.isFinite, old.position > 0 {
            entries = [old.record.storageKey: Entry(position: old.position, completed: false, updatedAt: .distantPast)]
            persist()
        } else {
            entries = [:]
        }
    }

    func entry(for record: SavedRecord) -> Entry? { entries[record.storageKey] }

    func resumePosition(for record: SavedRecord) -> TimeInterval? {
        guard let entry = entry(for: record), !entry.completed else { return nil }
        return entry.position
    }

    var cloudEntries: [String: Entry] { entries.filter { $0.key.hasPrefix(Self.cloudPrefix) } }

    static func mergeCloudEntries(_ incoming: [String: Entry], into current: inout [String: Entry]) {
        for (key, entry) in incoming where key.hasPrefix(cloudPrefix) && entry.position.isFinite && entry.position >= 0 {
            if let previous = current[key] {
                if previous.updatedAt > entry.updatedAt { continue }
                if previous.updatedAt == entry.updatedAt {
                    if previous.completed != entry.completed {
                        if previous.completed { continue }
                    } else if previous.position >= entry.position {
                        continue
                    }
                }
            }
            current[key] = entry
        }
    }

    mutating func mergeCloudEntries(_ incoming: [String: Entry]) {
        var merged = entries
        Self.mergeCloudEntries(incoming, into: &merged)
        guard merged != entries else { return }
        entries = merged
        persist()
    }

    func mostRecentUnfinished(in records: [SavedRecord]) -> SavedRecord? {
        records.compactMap { record -> (SavedRecord, Date)? in
            guard let entry = entry(for: record), !entry.completed else { return nil }
            return (record, entry.updatedAt)
        }.max { $0.1 < $1.1 }?.0
    }

    @discardableResult
    mutating func save(for record: SavedRecord, position: TimeInterval, completed: Bool = false) -> Bool {
        guard position.isFinite, position >= 0 else { return false }
        if let previous = entry(for: record),
           previous.position == position, previous.completed == completed { return false }
        entries[record.storageKey] = Entry(position: position, completed: completed)
        persist()
        return true
    }

    private func persist() {
        if let data = try? JSONEncoder().encode(entries) {
            defaults.set(data, forKey: Self.key)
        }
    }
}

#if os(iOS)
actor CloudListeningProgress {
    static let shared = CloudListeningProgress()
    private typealias Entries = [String: ListeningProgressLibrary.Entry]

    // Each installation writes its own file so two devices can save independently.
    func synchronize(bookmark: Data, deviceID: UUID, local: [String: ListeningProgressLibrary.Entry]) throws
        -> [String: ListeningProgressLibrary.Entry] {
        var stale = false
        let root = try URL(resolvingBookmarkData: bookmark, options: .withoutUI, relativeTo: nil, bookmarkDataIsStale: &stale)
        guard root.startAccessingSecurityScopedResource() else { throw CocoaError(.fileReadNoPermission) }
        defer { root.stopAccessingSecurityScopedResource() }

        let folder = root.appendingPathComponent("听读进度", isDirectory: true)
        let files = FileManager.default
        if !files.fileExists(atPath: folder.path) {
            guard !local.isEmpty else { return [:] }
            try files.createDirectory(at: folder, withIntermediateDirectories: true)
        }
        let ownFile = folder.appendingPathComponent(deviceID.uuidString).appendingPathExtension("json")
        var own: Entries = [:]
        var merged: Entries = [:]
        for url in try files.contentsOfDirectory(at: folder, includingPropertiesForKeys: nil, options: .skipsHiddenFiles)
            where url.pathExtension == "json" && UUID(uuidString: url.deletingPathExtension().lastPathComponent) != nil {
            try Task.checkCancellation()
            if url == ownFile {
                own = try read(url)
            } else if let entries = try? read(url) {
                ListeningProgressLibrary.mergeCloudEntries(entries, into: &merged)
            }
        }
        var updated = own
        ListeningProgressLibrary.mergeCloudEntries(local, into: &updated)
        if updated != own {
            let data = try JSONEncoder().encode(updated)
            var coordinationError: NSError?
            var writeError: Error?
            NSFileCoordinator().coordinate(writingItemAt: ownFile, options: .forReplacing, error: &coordinationError) { url in
                do { try data.write(to: url, options: .atomic) }
                catch { writeError = error }
            }
            if let error = coordinationError ?? writeError { throw error }
        }
        ListeningProgressLibrary.mergeCloudEntries(updated, into: &merged)
        return merged
    }

    private func read(_ url: URL) throws -> Entries {
        var data: Data?
        var coordinationError: NSError?
        var readError: Error?
        NSFileCoordinator().coordinate(readingItemAt: url, options: [], error: &coordinationError) { url in
            do { data = try Data(contentsOf: url) }
            catch { readError = error }
        }
        if let error = coordinationError ?? readError { throw error }
        guard let data else { throw CocoaError(.fileReadUnknown) }
        return try JSONDecoder().decode(Entries.self, from: data)
    }
}
#endif
