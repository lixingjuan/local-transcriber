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
    var explicitPublishedDate: Date? = nil
    var distinguishCloudPath: Bool? = nil

    private var cloudFolderName: String? {
        cloudFolder?.split(separator: "/").last.map(String.init)
    }

    var recordingKey: String {
        guard let folder = cloudFolderName else { return id.uuidString }
        // A move between categories ordinarily keeps the same playback progress.
        let package = distinguishCloudPath == true ? cloudFolder ?? folder : folder
        return ["icloud", package, jsonName, audioName].joined(separator: "\u{0}")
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
        if let explicitPublishedDate { return explicitPublishedDate }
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
        let value = "20" + code
        guard let date = formatter.date(from: value), formatter.string(from: date) == value else { return nil }
        return date
    }

    static func newestEpisodesFirst(_ records: [Self]) -> [Self] {
        var utc = Calendar(identifier: .gregorian)
        utc.timeZone = .gmt
        var local = utc
        local.timeZone = .current
        return records.map { record in
            let published = record.publishedDate.flatMap { local.date(from: utc.dateComponents([.year, .month, .day], from: $0)) }
            return (record: record, date: published ?? record.addedAt, key: record.storageKey)
        }.sorted { lhs, rhs in
            if lhs.date != rhs.date { return lhs.date > rhs.date }
            if lhs.record.addedAt != rhs.record.addedAt { return lhs.record.addedAt > rhs.record.addedAt }
            return lhs.key < rhs.key
        }.map(\.record)
    }
}

struct ListeningLibrary {
    let folders: [[String]: [[String]]]
    let recordings: [[String]: [SavedRecord]]

    init(cloudFolders: [[String]], records: [SavedRecord]) {
        let folders = Set(cloudFolders)
        self.folders = Dictionary(grouping: folders, by: { Array($0.dropLast()) })
            .mapValues { paths in
                paths.sorted {
                    let lhs = $0.last ?? "", rhs = $1.last ?? ""
                    let order = lhs.localizedStandardCompare(rhs)
                    return order == .orderedSame ? lhs < rhs : order == .orderedAscending
                }
            }
        recordings = Dictionary(grouping: records) { record in
            let components = record.cloudFolder?.split(separator: "/").map(String.init) ?? []
            return components.first == CloudListeningFiles.directoryName
                ? Array(components.dropFirst().dropLast()) : []
        }.mapValues(SavedRecord.newestEpisodesFirst)
    }

    func contains(_ path: [String]) -> Bool {
        path.isEmpty || folders[Array(path.dropLast()), default: []].contains(path)
    }

    func orderedRecordings(in path: [String] = []) -> [SavedRecord] {
        folders[path, default: []].flatMap { orderedRecordings(in: $0) } + recordings[path, default: []]
    }
}

enum CloudListeningFiles {
    static let directoryName = "转写资料"
    private static let audioExtensions: Set<String> = ["mp3", "m4a", "wav", "aac", "aiff", "aif", "flac", "caf", "mp4"]

    struct Package {
        let directory: URL
        let path: [String]
        let transcript: URL
        let audio: [URL]
    }

    static func scan(in root: URL) throws -> (folders: [[String]], packages: [Package]) {
        let files = FileManager.default
        let keys: Set<URLResourceKey> = [.isDirectoryKey, .isSymbolicLinkKey]
        func children(_ directory: URL) throws -> [URL] {
            try files.contentsOfDirectory(at: directory, includingPropertiesForKeys: Array(keys), options: [.skipsHiddenFiles])
                .sorted { $0.lastPathComponent < $1.lastPathComponent }
        }
        func isDirectory(_ url: URL) -> Bool {
            guard let values = try? url.resourceValues(forKeys: keys) else { return false }
            return values.isDirectory == true && values.isSymbolicLink != true
        }
        func package(_ directory: URL, path: [String], children: [URL]) -> Package? {
            let media = children.filter { audioExtensions.contains($0.pathExtension.lowercased()) && !isDirectory($0) }
            guard !media.isEmpty else { return nil }
            let json = children.filter {
                $0.pathExtension.lowercased() == "json" && !$0.lastPathComponent.hasSuffix(".dialogue.json") && !isDirectory($0)
            }
            guard let transcript = json.first(where: { $0.lastPathComponent == "transcript.json" })
                       ?? (json.count == 1 ? json.first : nil) else { return nil }
            return Package(directory: directory, path: path, transcript: transcript, audio: media)
        }

        var folders: [[String]] = []
        var packages: [Package] = []
        let roots = try children(root).filter(isDirectory)
        var pending: [(URL, [String])] = []
        if let grouped = roots.first(where: { $0.lastPathComponent == directoryName }) {
            pending = try children(grouped).filter(isDirectory).map { ($0, [directoryName, $0.lastPathComponent]) }
        }
        while let (directory, path) = pending.popLast() {
            try Task.checkCancellation()
            let entries = (try? children(directory)) ?? []
            if let recording = package(directory, path: path, children: entries) {
                packages.append(recording)
            } else {
                folders.append(Array(path.dropFirst()))
                pending.append(contentsOf: entries.filter(isDirectory).map { ($0, path + [$0.lastPathComponent]) })
            }
        }
        // The layout before 转写资料 used immediate children of the authorized folder.
        for directory in roots where directory.lastPathComponent != directoryName {
            try Task.checkCancellation()
            if let entries = try? children(directory),
               let recording = package(directory, path: [directory.lastPathComponent], children: entries) {
                packages.append(recording)
            }
        }
        return (folders, packages)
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
