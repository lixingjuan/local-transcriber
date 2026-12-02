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

    private var cloudFolderName: String? {
        cloudFolder?.split(separator: "/").last.map(String.init)
    }

    var storageKey: String {
        guard let folder = cloudFolderName else { return id.uuidString }
        // Keep the same identity when refreshing iCloud or moving a legacy folder.
        return ["icloud", folder, jsonName, audioName].joined(separator: "\u{0}")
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

    static func newestEpisodeFirst(_ lhs: Self, _ rhs: Self) -> Bool {
        let lhsDate = lhs.publishedDate ?? lhs.addedAt
        let rhsDate = rhs.publishedDate ?? rhs.addedAt
        if lhsDate != rhsDate { return lhsDate > rhsDate }
        if lhs.addedAt != rhs.addedAt { return lhs.addedAt > rhs.addedAt }
        return lhs.storageKey < rhs.storageKey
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

    init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
        if let data = defaults.data(forKey: Self.key),
           let decoded = try? JSONDecoder().decode([String: Entry].self, from: data) {
            entries = decoded
        } else if let data = defaults.data(forKey: "lastListeningProgress"),
                  let old = try? JSONDecoder().decode(LegacyProgress.self, from: data),
                  old.position.isFinite, old.position > 0 {
            entries = [old.record.storageKey: Entry(position: old.position, completed: false)]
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

    var mostRecentUnfinishedIsInCloud: Bool {
        entries.filter { !$0.value.completed }.max { $0.value.updatedAt < $1.value.updatedAt }?
            .key.hasPrefix("icloud\u{0}") == true
    }

    func mostRecentUnfinished(in records: [SavedRecord]) -> SavedRecord? {
        records.compactMap { record -> (SavedRecord, Date)? in
            guard let entry = entry(for: record), !entry.completed else { return nil }
            return (record, entry.updatedAt)
        }.max { $0.1 < $1.1 }?.0
    }

    mutating func save(for record: SavedRecord, position: TimeInterval, completed: Bool = false) {
        guard position.isFinite, position >= 0 else { return }
        if let previous = entry(for: record),
           previous.position == position, previous.completed == completed { return }
        entries[record.storageKey] = Entry(position: position, completed: completed)
        persist()
    }

    private func persist() {
        if let data = try? JSONEncoder().encode(entries) {
            defaults.set(data, forKey: Self.key)
        }
    }
}
