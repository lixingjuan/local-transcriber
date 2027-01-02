import SwiftUI
import AVFoundation
import CryptoKit
import MediaPlayer
import NaturalLanguage
import Translation
import UIKit
import UniformTypeIdentifiers

private extension ListeningStatus {
    var dot: some View {
        let color: Color = switch self {
        case .unmarked: Color(red: 0x90/255.0, green: 0x96/255.0, blue: 0x9c/255.0)
        case .review: Color(red: 0xc9/255.0, green: 0x8c/255.0, blue: 0x13/255.0)
        case .mastered: Color(red: 0x30/255.0, green: 0x88/255.0, blue: 0x58/255.0)
        }
        return Circle().fill(color).frame(width: 7, height: 7).accessibilityHidden(true)
    }
}

struct Transcript: Decodable {
    struct Chapter: Decodable, Equatable {
        let title: String
        let start: Double
        let end: Double
    }

    struct Segment: Decodable {
        private struct Word: Decodable {
            let offset: Int
            let length: Int
            let start: Double
            let end: Double
        }

        let start: Double
        let end: Double
        let text: String
        let translation: String?
        private let words: [Word]
        private let originalOffset: Int

        var hasWordTimings: Bool { !words.isEmpty }

        private enum CodingKeys: String, CodingKey {
            case start, end, text, translation, speaker, words
        }

        init(from decoder: Decoder) throws {
            let fields = try decoder.container(keyedBy: CodingKeys.self)
            start = try fields.decode(Double.self, forKey: .start)
            end = try fields.decode(Double.self, forKey: .end)
            let original = try fields.decode(String.self, forKey: .text).trimmingCharacters(in: .whitespacesAndNewlines)
            // Match the Mac row's UTF-16 offsets for speaker-labelled transcripts.
            let speaker = (try? fields.decode(String.self, forKey: .speaker))?
                .trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
            let prefix = speaker.isEmpty ? "" : speaker + "："
            originalOffset = prefix.utf16.count
            text = prefix + original
            let length = original.utf16.count
            let segmentEnd = end
            words = ((try? fields.decode([Word].self, forKey: .words)) ?? []).filter {
                $0.offset >= 0 && $0.offset < length && $0.length > 0 && $0.length <= length - $0.offset
                    && $0.start >= 0 && $0.start <= min($0.end, segmentEnd) && $0.end.isFinite
            }
            let value = (try? fields.decode(String.self, forKey: .translation))?
                .trimmingCharacters(in: .whitespacesAndNewlines)
            translation = value.flatMap { $0.isEmpty ? nil : $0 }
        }

        func wordPlaybackStart(at offset: Int, length: Int = 1) -> TimeInterval? {
            let relative = offset - originalOffset
            guard let word = words.lazy.filter({
                $0.offset < relative + length && relative < $0.offset + $0.length
            }).min(by: { $0.offset < $1.offset })
            else { return nil }
            let gap = max(0, word.offset - relative)
            if gap > 0 {
                let prefix = (text as NSString).substring(with: NSRange(location: offset, length: gap))
                if prefix.rangeOfCharacter(from: .alphanumerics) != nil { return nil }
            }
            return max(start, word.start)
        }

        func markedAudioRange(_ part: MarkPart, translation displayedTranslation: String?, wholeSentence: Bool = false) -> Range<Double>? {
            let source = part.type == .original ? text : (displayedTranslation ?? "")
            guard let selection = part.range(in: source), start.isFinite, end.isFinite, start >= 0, end > start else {
                return nil
            }
            if wholeSentence || (selection.location == 0 && selection.length == source.utf16.count) { return start..<end }
            guard part.type == .original else { return nil }
            let selectedEnd = NSMaxRange(selection)
            let units = Array(source.utf16)
            func hasLetters(_ lower: Int, _ upper: Int) -> Bool {
                guard lower < upper else { return false }
                return String(decoding: units[lower..<upper], as: UTF16.self).rangeOfCharacter(from: .alphanumerics) != nil
            }
            var covered = selection.location
            var first = end
            var last = start
            for word in words.sorted(by: { $0.offset < $1.offset }) {
                let left = word.offset + originalOffset
                let right = left + word.length
                guard left < selectedEnd && right > selection.location else { continue }
                let wordStart = max(start, word.start)
                let wordEnd = min(end, word.end)
                guard !hasLetters(left, selection.location), !hasLetters(selectedEnd, right),
                      !hasLetters(covered, left), wordEnd > wordStart else { return nil }
                first = min(first, wordStart)
                last = max(last, wordEnd)
                covered = max(covered, right)
            }
            guard first < last, !hasLetters(covered, selectedEnd) else { return nil }
            return first..<last
        }
    }
    struct Metadata: Decodable {
        struct BBCEpisode: Decodable {
            let id: String?
            let programme: String?
            let title: String?
            let url: String?
            let worksheet_url: String?
            let transcript_url: String?
            let video_url: String?

            var worksheet: URL? { bbcResourceURL(worksheet_url) }

            var links: [(label: String, url: URL)] {
                [("英文原稿", transcript_url),
                 ("视频", video_url), ("BBC 单集页面", url)].compactMap { label, address in
                    bbcResourceURL(address).map { (label, $0) }
                }
            }
        }

        let duration_seconds: Double?
        let bbc_episode: BBCEpisode?
        let transcript_revision: String?
        let title: String?
        let source: String?
        let published_date: String?
        let published_at: String?

        var publishedDate: Date? {
            for value in [published_date, published_at].compactMap({ $0 }) {
                let day = String(value.prefix(10))
                if day.count == 10,
                   let date = try? Date.ISO8601FormatStyle(timeZone: .gmt).year().month().day().parse(day) {
                    return date
                }
            }
            return nil
        }
    }
    let metadata: Metadata?
    let chapters: [Chapter]?
    let segments: [Segment]

    var hasTranslation: Bool {
        segments.contains { $0.translation != nil }
    }
}

private func recordingArtwork(for record: SavedRecord) -> MPMediaItemArtwork {
    let palettes: [(UInt32, UInt32)] = [
        (0x14284E, 0x2E72BA), (0x103B42, 0x168878),
        (0x48204F, 0xA64581), (0x552528, 0xBF593E),
        (0x252455, 0x6756B4), (0x52351D, 0xA16C20),
        (0x203B36, 0x5C8249), (0x253149, 0x477E9C),
    ]
    // Cloud records may get a new UUID after a refresh or move to the grouped folder.
    let seed = Array(SHA256.hash(data: Data(record.storageKey.utf8)))
    let (shadow, light) = palettes[Int(seed[0]) % palettes.count]
    let size = CGSize(width: 1024, height: 1024)
    let format = UIGraphicsImageRendererFormat()
    format.scale = 1
    format.opaque = true
    let image = UIGraphicsImageRenderer(size: size, format: format).image { rendering in
        let context = rendering.cgContext
        let background = artworkColor(shadow)
        context.setFillColor(background)
        context.fill(CGRect(origin: .zero, size: size))
        let colors = [artworkColor(light), background]
        if let gradient = CGGradient(colorsSpace: CGColorSpace(name: CGColorSpace.sRGB), colors: colors as CFArray, locations: nil) {
            context.drawLinearGradient(gradient, start: CGPoint(x: 0, y: 120),
                                       end: CGPoint(x: 900, y: 1024),
                                       options: [.drawsBeforeStartLocation, .drawsAfterEndLocation])
        }

        let center = size.width / 2
        UIColor.white.withAlphaComponent(0.10).setFill()
        UIBezierPath(ovalIn: CGRect(x: center - 322, y: center - 322, width: 644, height: 644)).fill()
        UIColor.white.setFill()
        let envelope: [CGFloat] = [70, 145, 230, 320, 386, 320, 230, 145, 70]
        for (index, amplitude) in envelope.enumerated() {
            let variation = 0.70 + 0.42 * CGFloat(seed[index + 1]) / 255
            let height = amplitude * variation
            let x = center + CGFloat(index - envelope.count / 2) * 54 - 14
            let bar = CGRect(x: x, y: center - height / 2, width: 28, height: height)
            UIBezierPath(roundedRect: bar, cornerRadius: 14).fill()
        }
    }

    return MPMediaItemArtwork(boundsSize: size) { requestedSize in
        guard requestedSize.width > 0, requestedSize.height > 0, requestedSize != size else { return image }
        let thumbnailFormat = UIGraphicsImageRendererFormat()
        thumbnailFormat.scale = 1
        thumbnailFormat.opaque = true
        let edge = max(requestedSize.width, requestedSize.height)
        let crop = CGRect(x: (requestedSize.width - edge) / 2, y: (requestedSize.height - edge) / 2,
                          width: edge, height: edge)
        return UIGraphicsImageRenderer(size: requestedSize, format: thumbnailFormat).image { _ in
            image.draw(in: crop)
        }
    }
}

private func artworkColor(_ rgb: UInt32) -> CGColor {
    UIColor(red: CGFloat((rgb >> 16) & 255) / 255, green: CGFloat((rgb >> 8) & 255) / 255,
            blue: CGFloat(rgb & 255) / 255, alpha: 1).cgColor
}

private func playbackClock(_ seconds: TimeInterval) -> String {
    let count = max(0, Int(seconds))
    if count >= 3600 {
        return String(format: "%d:%02d:%02d", count / 3600, count / 60 % 60, count % 60)
    }
    return String(format: "%02d:%02d", count / 60, count % 60)
}

// The loader only creates the player. The main actor owns all subsequent use.
private struct LoadedRecording: @unchecked Sendable {
    let transcript: Transcript
    let player: AVAudioPlayer
    let translationFingerprint: String
    let translationCacheURL: URL
    let cachedTranslations: [Int: String]
}

private struct TranslationSyncCandidate: Sendable {
    let folder: String
    let fingerprint: String
    let local: [Int: String]
    let segmentCount: Int
}

private final class PlaybackEndObserver: NSObject, AVAudioPlayerDelegate {
    let onFinish: @MainActor (ObjectIdentifier) -> Void

    init(onFinish: @escaping @MainActor (ObjectIdentifier) -> Void) {
        self.onFinish = onFinish
    }

    func audioPlayerDidFinishPlaying(_ player: AVAudioPlayer, successfully flag: Bool) {
        guard flag else { return }
        let identity = ObjectIdentifier(player)
        Task { @MainActor [onFinish] in onFinish(identity) }
    }
}

enum SentencePlaybackMode: Int, CaseIterable {
    case continuous = 1
    case twice = 2
    case threeTimes = 3
    case fiveTimes = 5
    case unlimited = 0

    var label: String {
        switch self {
        case .continuous: "正常播放（每句 1 遍）"
        case .unlimited: "无限循环"
        default: "每句 \(rawValue) 遍"
        }
    }

    func shouldRepeat(after passes: Int) -> Bool {
        self == .unlimited || passes < rawValue
    }
}

struct SentenceRepeatProgress {
    private(set) var index: Int
    private(set) var plays = 1
    var start: TimeInterval? = nil

    mutating func finishPass(mode: SentencePlaybackMode, nextIndex: Int?) -> Bool {
        if mode.shouldRepeat(after: plays) {
            plays += 1
        } else if let nextIndex, nextIndex > index {
            self = Self(index: nextIndex)
        } else {
            return false
        }
        return true
    }
}

private struct MarkPlayback {
    static let leadIn: TimeInterval = 0.2
    static let tail: TimeInterval = 0.3

    struct Span {
        var time: Range<Double>
        let segment: Int
    }

    struct Entry {
        let parts: [MarkPart]
        let spans: [Span]
    }

    let entries: [Entry]
    var count: Int
    var index = 0
    var span = 0
    var iteration = 1

    var current: Span { entries[index].spans[span] }

    mutating func advance() -> Bool {
        span += 1
        if span == entries[index].spans.count {
            span = 0
            iteration += 1
            if iteration > count {
                iteration = 1
                index += 1
            }
        }
        return index < entries.count
    }
}

@MainActor final class ReaderModel: ObservableObject {
    @Published var transcript: Transcript?
    @Published private(set) var cachedTranslations: [Int: String] = [:]
    @Published var title = "导入转写文件开始听读" {
        didSet { updateNowPlayingInfo() }
    }
    @Published var error: String?
    @Published var currentSegment: Int?
    @Published private(set) var currentChapter: Transcript.Chapter?
    @Published var playing = false
    @Published var rate: Float = 1
    @Published var sentencePlaybackMode: SentencePlaybackMode = .continuous {
        didSet {
            guard sentencePlaybackMode != oldValue else { return }
            startSentenceRepeat()
            if playing {
                stopProgressTimer()
                startProgressTimer()
            }
        }
    }
    @Published var sequentialPlaybackEnabled = (UserDefaults.standard.object(forKey: "sequentialPlaybackEnabled") as? Bool) ?? true {
        didSet {
            guard sequentialPlaybackEnabled != oldValue else { return }
            UserDefaults.standard.set(sequentialPlaybackEnabled, forKey: "sequentialPlaybackEnabled")
        }
    }
    @Published private(set) var selectedRecord: SavedRecord?
    @Published private(set) var loadingRecord = false
    @Published private(set) var recordLoadError: String?
    @Published private(set) var records: [SavedRecord] = [] {
        didSet {
            cachedListeningLibrary = nil
            updateNextTrackCommand()
        }
    }
    @Published private(set) var cloudRecords: [SavedRecord] = [] {
        didSet {
            cachedListeningLibrary = nil
            updateNextTrackCommand()
        }
    }
    private var cloudFolders: [[String]] = []
    @Published var cloudConnected = false
    @Published private(set) var refreshingCloudRecords = false
    @Published private var finishedInitialCloudScan = false
    @Published private var listeningProgress = ListeningProgressLibrary()
    @Published private var listeningStatuses: [String: ListeningStatusEntry] = {
        guard let data = UserDefaults.standard.data(forKey: "listeningStatuses.v1"),
              let entries = try? JSONDecoder().decode([String: ListeningStatusEntry].self, from: data) else { return [:] }
        return entries.filter { $0.value.isValid }
    }()
    @Published private var markCounts: [String: Int] = [:]
    private var openRecord: SavedRecord?
    private var recordLoadTask: Task<Void, Never>?
    private var trackTransitionBackgroundTask = UIBackgroundTaskIdentifier.invalid
    private var translationCacheURL: URL?
    private var translationFingerprint: String?
    private var syncingTranslations = Set<String>()
    private var nowPlayingArtwork: MPMediaItemArtwork?
    private var lastProgressWrite: TimeInterval = 0
    private var audio: AVAudioPlayer?
    private var progressTimer: Timer?
    private var remoteCommandTargets: [(MPRemoteCommand, Any)] = []
    private var hasStartedPlayback = false
    private var importedJSON: (String, Data)?
    private var importedAudio: (URL, String)?
    private var sentenceRepeat: SentenceRepeatProgress?
    @Published private var markPlayback: MarkPlayback?
    @Published private(set) var markPlaybackNotice: String?
    @Published var selectedMark: [MarkPart]?
    var activeMark: [MarkPart]? { markPlayback.map { $0.entries[$0.index].parts } }
    var markPlaybackStatus: String? {
        markPlayback.map { "标记 \($0.index + 1)/\($0.entries.count) · 第 \($0.iteration)/\($0.count) 遍" }
    }
    func canStepMark(by step: Int) -> Bool {
        guard let queue = markPlayback else { return false }
        return queue.entries.indices.contains(queue.index + step)
    }

    func stepMark(by step: Int) {
        guard var queue = markPlayback, queue.entries.indices.contains(queue.index + step) else { return }
        queue.index += step
        queue.span = 0
        queue.iteration = 1
        markPlayback = queue
        playMarkSpan()
    }

    func setMarkRepeatCount(_ count: Int) {
        guard var queue = markPlayback else { return }
        queue.count = min(99, max(1, count))
        queue.iteration = min(queue.iteration, queue.count)
        markPlayback = queue
    }
    private var cloudRefreshTask: Task<Void, Never>?
    private var cloudTranslationMigration: Task<Void, Never>?
    private var cachedListeningLibrary: ListeningLibrary?

    fileprivate var listeningLibrary: ListeningLibrary {
        if let cachedListeningLibrary { return cachedListeningLibrary }
        let library = ListeningLibrary(cloudFolders: cloudFolders, records: cloudRecords + records)
        cachedListeningLibrary = library
        return library
    }

    var audioDuration: TimeInterval? {
        guard let duration = audio?.duration, duration.isFinite, duration > 0 else { return nil }
        return duration
    }

    var playbackPosition: TimeInterval { audio?.currentTime ?? 0 }

    private func nextRecord(after record: SavedRecord) -> SavedRecord? {
        let ordered = listeningLibrary.orderedRecordings()
        guard let index = ordered.firstIndex(where: { $0.isSameRecording(as: record) }) else { return nil }
        return ordered.dropFirst(index + 1).first { !$0.isSameRecording(as: record) }
    }

    private let progressDeviceID: UUID = {
        let key = "listeningProgressDeviceID"
        if let value = UserDefaults.standard.string(forKey: key), let id = UUID(uuidString: value) { return id }
        let id = UUID()
        UserDefaults.standard.set(id.uuidString, forKey: key)
        return id
    }()
    private lazy var playbackEndObserver = PlaybackEndObserver { [weak self] identity in
        guard let self, self.hasStartedPlayback, let audio = self.audio,
              ObjectIdentifier(audio) == identity, !audio.isPlaying else { return }
        self.refreshPlaybackPosition(reachedFileEnd: true)
    }

    init() {
        loadRecords()
    }

    var continuationRecord: SavedRecord? {
        guard !waitingForCloudContinuation else { return nil }
        return listeningProgress.mostRecentUnfinished(in: cloudRecords + records)
    }

    var waitingForCloudContinuation: Bool {
        !finishedInitialCloudScan && UserDefaults.standard.data(forKey: "icloudFolderBookmark") != nil
    }

    func progressLabel(for record: SavedRecord) -> String {
        guard let progress = listeningProgress.entry(for: record) else { return "未听" }
        if progress.completed { return "已听完" }
        return progress.position > 0 ? "听到 \(playbackClock(progress.position))" : "听了一部分"
    }

    func learningStatus(for record: SavedRecord) -> ListeningStatus {
        listeningStatuses[record.recordingKey]?.status ?? .unmarked
    }

    func setLearningStatus(_ status: ListeningStatus, for record: SavedRecord) {
        guard status != learningStatus(for: record) else { return }
        let key = record.recordingKey
        let entry = ListeningStatusEntry(status: status, device: progressDeviceID, previous: listeningStatuses[key])
        mergeLearningStatuses([key: entry])
        if record.cloudFolder != nil {
            Task { await synchronizeLearningStatuses(records: [record]) }
        }
    }

    private func mergeLearningStatuses(_ incoming: [String: ListeningStatusEntry]) {
        let newer = incoming.filter { $0.value.isNewer(than: listeningStatuses[$0.key]) }
        guard !newer.isEmpty else { return }
        listeningStatuses.merge(newer) { _, latest in latest }
        if let data = try? JSONEncoder().encode(listeningStatuses) {
            UserDefaults.standard.set(data, forKey: "listeningStatuses.v1")
        }
    }

    func synchronizeLearningStatuses(records: [SavedRecord]? = nil) async {
        let defaults = UserDefaults.standard
        guard let bookmark = defaults.data(forKey: "icloudFolderBookmark") else { return }
        var folders: [String: String] = [:]
        for record in records ?? cloudRecords {
            folders[record.recordingKey] = record.cloudFolder
        }
        guard !folders.isEmpty else { return }
        do {
            let incoming = try await CloudListeningStatus.shared.synchronize(
                bookmark: bookmark, folders: folders, device: progressDeviceID, local: listeningStatuses
            )
            guard !Task.isCancelled, defaults.data(forKey: "icloudFolderBookmark") == bookmark else { return }
            mergeLearningStatuses(incoming)
        } catch {
            if !Task.isCancelled { NSLog("Learning status sync failed: %@", error.localizedDescription) }
        }
    }

    func markCount(for record: SavedRecord) -> Int {
        markCounts[record.storageKey, default: 0]
    }

    deinit {
        cloudRefreshTask?.cancel()
        recordLoadTask?.cancel()
        progressTimer?.invalidate()
        for (command, target) in remoteCommandTargets {
            command.removeTarget(target)
        }
    }

    func connectCloudFolder(_ url: URL) {
        let didStartAccess = url.startAccessingSecurityScopedResource()
        defer { if didStartAccess { url.stopAccessingSecurityScopedResource() } }
        do {
            var isDirectory: ObjCBool = false
            guard FileManager.default.fileExists(atPath: url.path, isDirectory: &isDirectory), isDirectory.boolValue else {
                throw CocoaError(.fileNoSuchFile)
            }
            let data = try url.bookmarkData()
            UserDefaults.standard.set(data, forKey: "icloudFolderBookmark")
            refreshCloudRecords()
        } catch { self.error = "无法保存所选文件夹授权（\(url.lastPathComponent)）：\(error.localizedDescription)" }
    }

    func refreshCloudRecords() {
        cloudRefreshTask?.cancel()
        cloudTranslationMigration?.cancel()
        guard let data = UserDefaults.standard.data(forKey: "icloudFolderBookmark") else { return }
        refreshingCloudRecords = true
        let deviceID = progressDeviceID
        cloudRefreshTask = Task { [weak self] in
            let scan = Task.detached(priority: .userInitiated) {
                try Self.readCloudRecords(bookmark: data)
            }
            do {
                let result = try await withTaskCancellationHandler {
                    try await scan.value
                } onCancel: {
                    scan.cancel()
                }
                try Task.checkCancellation()
                if let bookmark = result.renewedBookmark {
                    UserDefaults.standard.set(bookmark, forKey: "icloudFolderBookmark")
                }
                await self?.synchronizeListeningProgress()
                try Task.checkCancellation()
                self?.cloudFolders = result.folders
                self?.updateCloudMarkCounts(for: result.records, snapshots: result.markSnapshots)
                self?.cloudRecords = result.records
                if let reader = self, let selected = reader.selectedRecord,
                   let replacement = result.records.first(where: { $0.recordingKey == selected.recordingKey }) {
                    if let revision = replacement.transcriptRevision, revision != selected.transcriptRevision {
                        reader.selectRecording(replacement)
                    } else if replacement.cloudFolder != selected.cloudFolder {
                        if reader.loadingRecord || reader.recordLoadError != nil {
                            reader.selectRecording(replacement)
                        } else {
                            var relocated = selected
                            relocated.cloudFolder = replacement.cloudFolder
                            reader.selectedRecord = relocated
                            if reader.openRecord?.isSameRecording(as: selected) == true {
                                reader.openRecord = relocated
                            }
                        }
                    }
                }
                self?.cloudConnected = true
                self?.refreshingCloudRecords = false
                self?.finishedInitialCloudScan = true
                let bookmark = result.renewedBookmark ?? data
                let candidates = result.translationMigrations
                if !candidates.isEmpty {
                    self?.cloudTranslationMigration = Task.detached(priority: .utility) {
                        Self.migrateCloudTranslations(candidates, bookmark: bookmark, deviceID: deviceID)
                    }
                }
                await self?.synchronizeLearningStatuses()
            } catch {
                guard !Task.isCancelled else { return }
                self?.error = "读取 iCloud 文件夹失败：\(error.localizedDescription)"
                self?.cloudConnected = false
                self?.refreshingCloudRecords = false
                self?.finishedInitialCloudScan = true
            }
        }
    }

    func synchronizeListeningProgress() async {
        let defaults = UserDefaults.standard
        guard let bookmark = defaults.data(forKey: "icloudFolderBookmark") else { return }
        do {
            let incoming = try await CloudListeningProgress.shared.synchronize(
                bookmark: bookmark, deviceID: progressDeviceID, local: listeningProgress.cloudEntries
            )
            guard !Task.isCancelled, defaults.data(forKey: "icloudFolderBookmark") == bookmark else { return }
            let previous = openRecord.flatMap { listeningProgress.entry(for: $0) }
            listeningProgress.mergeCloudEntries(incoming)
            if let record = openRecord, let audio, !audio.isPlaying, let transcript,
               let entry = listeningProgress.entry(for: record), entry != previous {
                let position = entry.completed || entry.position >= audio.duration ? 0 : entry.position
                audio.currentTime = position
                currentSegment = segmentIndex(at: position, in: transcript.segments)
                updateCurrentChapter(at: position)
                startSentenceRepeat()
                updateNowPlayingInfo()
            }
        } catch {
            if !Task.isCancelled { NSLog("Listening progress sync failed: %@", error.localizedDescription) }
        }
    }

    private func publishListeningProgress(for record: SavedRecord) {
        guard record.cloudFolder != nil else { return }
        Task { await synchronizeListeningProgress() }
    }

    private nonisolated static func cloudRecordFolder(_ path: String, in root: URL) -> URL {
        let listedFolder = root.appendingPathComponent(path, isDirectory: true)
        if !path.contains("/") && !FileManager.default.fileExists(atPath: listedFolder.path) {
            return root.appendingPathComponent(CloudListeningFiles.directoryName, isDirectory: true)
                .appendingPathComponent(path, isDirectory: true)
        }
        return listedFolder
    }

    private nonisolated static func readCloudRecords(bookmark: Data) throws
        -> (records: [SavedRecord], folders: [[String]], renewedBookmark: Data?,
            translationMigrations: [TranslationSyncCandidate],
            markSnapshots: [UUID: (fingerprint: String, shared: TranscriptMarks)]) {
        var stale = false
        let root = try URL(resolvingBookmarkData: bookmark, options: .withoutUI, relativeTo: nil, bookmarkDataIsStale: &stale)
        guard root.startAccessingSecurityScopedResource() else { throw CocoaError(.fileReadNoPermission) }
        defer { root.stopAccessingSecurityScopedResource() }
        let files = FileManager.default
        let scan = try CloudListeningFiles.scan(in: root)
        var found: [SavedRecord] = []
        var organizedKeys = Set<String>()
        var migrations: [TranslationSyncCandidate] = []
        var markSnapshots: [UUID: (fingerprint: String, shared: TranscriptMarks)] = [:]
        for package in scan.packages {
            try Task.checkCancellation()
            let folder = package.directory
            let json = package.transcript
            let relativeFolder = package.path.joined(separator: "/")
            let data = try? Data(contentsOf: json)
            let transcript = data.flatMap { try? JSONDecoder().decode(Transcript.self, from: $0) }
            let metadata = transcript?.metadata
            let sourceName = metadata?.source.map { URL(fileURLWithPath: $0).lastPathComponent }
            guard let audio = package.audio.first(where: { $0.lastPathComponent == sourceName }) ?? package.audio.first else { continue }
            let episode = metadata?.bbc_episode
            let title = [episode?.title, metadata?.title].compactMap { $0?.trimmingCharacters(in: .whitespacesAndNewlines) }
                .first { !$0.isEmpty } ?? folder.lastPathComponent
            let keys: Set<URLResourceKey> = [.creationDateKey, .contentModificationDateKey]
            let transcriptDates = try? json.resourceValues(forKeys: keys)
            let folderDates = try? folder.resourceValues(forKeys: keys)
            var record = SavedRecord(
                id: UUID(), title: title, jsonName: json.lastPathComponent, audioName: audio.lastPathComponent,
                addedAt: transcriptDates?.creationDate ?? folderDates?.creationDate ?? transcriptDates?.contentModificationDate ?? .distantPast,
                cloudFolder: relativeFolder, bbcEpisodeID: episode.map { $0.id ?? "" },
                bbcProgrammeSlug: episode?.programme, transcriptRevision: metadata?.transcript_revision,
                explicitPublishedDate: metadata?.publishedDate
            )
            if package.path.count > 1 {
                organizedKeys.insert(record.recordingKey)
            } else if organizedKeys.contains(record.recordingKey) {
                continue
            }
            var hasTranslation = transcript?.hasTranslation == true
            if let data, let transcript {
                let fingerprint = CloudTranslations.fingerprint(data)
                let sharedMarks = try? TranscriptMarks().readingSharedMarks(folder: folder, fingerprint: fingerprint)
                markSnapshots[record.id] = (fingerprint, sharedMarks ?? TranscriptMarks())
                let count = transcript.segments.count
                let local = CloudTranslations.validated(
                    readCachedTranslations(at: translationCacheURL(for: fingerprint)), segmentCount: count
                )
                if !local.isEmpty {
                    migrations.append(.init(folder: relativeFolder, fingerprint: fingerprint, local: local, segmentCount: count))
                }
                let shared = CloudTranslations.directory(in: folder, fingerprint: fingerprint)
                hasTranslation = hasTranslation || !local.isEmpty || files.fileExists(atPath: shared.path)
            }
            record.hasTranslation = hasTranslation
            found.append(record)
        }
        let duplicates = Dictionary(grouping: found.indices, by: { found[$0].recordingKey }).values
        for indices in duplicates where indices.count > 1 {
            for index in indices { found[index].distinguishCloudPath = true }
        }
        return (found, scan.folders, stale ? try root.bookmarkData() : nil, migrations, markSnapshots)
    }

    private nonisolated static func migrateCloudTranslations(
        _ candidates: [TranslationSyncCandidate], bookmark: Data, deviceID: UUID
    ) {
        var stale = false
        guard let root = try? URL(resolvingBookmarkData: bookmark, options: .withoutUI,
                                  relativeTo: nil, bookmarkDataIsStale: &stale),
              root.startAccessingSecurityScopedResource() else { return }
        defer { root.stopAccessingSecurityScopedResource() }
        for candidate in candidates {
            guard !Task.isCancelled else { return }
            do {
                _ = try CloudTranslations.synchronize(
                    folder: cloudRecordFolder(candidate.folder, in: root), fingerprint: candidate.fingerprint,
                    deviceID: deviceID, local: candidate.local, segmentCount: candidate.segmentCount
                )
            } catch {
                NSLog("Translation migration failed: %@", error.localizedDescription)
            }
        }
    }

    func importFiles(_ urls: [URL]) {
        error = nil
        for url in urls {
            guard url.startAccessingSecurityScopedResource() else { continue }
            defer { url.stopAccessingSecurityScopedResource() }
            do {
                if url.pathExtension.lowercased() == "json" {
                    let data = try Data(contentsOf: url)
                    _ = try JSONDecoder().decode(Transcript.self, from: data)
                    importedJSON = (url.lastPathComponent, data)
                } else if ["mp3", "m4a", "wav", "aac", "aiff"].contains(url.pathExtension.lowercased()) {
                    let localURL = Self.recordsDirectory().appendingPathComponent(UUID().uuidString).appendingPathExtension(url.pathExtension)
                    _ = try AVAudioPlayer(contentsOf: url)
                    try FileManager.default.copyItem(at: url, to: localURL)
                    importedAudio = (localURL, url.lastPathComponent)
                }
                saveImportedPairIfReady()
            } catch { self.error = "无法读取文件：\(error.localizedDescription)" }
        }
    }

    func selectRecording(_ record: SavedRecord, autoplay: Bool = false) {
        recordLoadTask?.cancel()
        endTrackTransition()
        if autoplay {
            trackTransitionBackgroundTask = UIApplication.shared.beginBackgroundTask(withName: "Open next recording") { [weak self] in
                self?.endTrackTransition()
            }
        }
        stopPlayback()
        selectedRecord = record
        loadingRecord = true
        recordLoadError = nil
        translationCacheURL = nil
        translationFingerprint = nil
        marks = TranscriptMarks()
        transcript = nil
        cachedTranslations = [:]
        title = record.title
        recordLoadTask = Task { [weak self] in
            guard let self, !Task.isCancelled else { return }
            do {
                try await self.open(record)
                try Task.checkCancellation()
                if autoplay, !self.resumePlayback() { self.recordLoadError = self.error }
            } catch {
                guard !Task.isCancelled else { return }
                self.recordLoadError = error.localizedDescription
            }
            self.loadingRecord = false
            self.endTrackTransition()
        }
    }

    private func endTrackTransition() {
        guard trackTransitionBackgroundTask != .invalid else { return }
        UIApplication.shared.endBackgroundTask(trackTransitionBackgroundTask)
        trackTransitionBackgroundTask = .invalid
    }

    private func open(_ record: SavedRecord) async throws {
        let bookmark = UserDefaults.standard.data(forKey: "icloudFolderBookmark")
        let loader = Task.detached(priority: .userInitiated) {
            let folder = Self.recordsDirectory()
            let jsonData: Data
            var audioURL = folder.appendingPathComponent(record.audioName)
            if let cloudFolder = record.cloudFolder, let bookmark {
                var stale = false
                let root = try URL(resolvingBookmarkData: bookmark, options: .withoutUI, relativeTo: nil, bookmarkDataIsStale: &stale)
                guard root.startAccessingSecurityScopedResource() else { throw CocoaError(.fileReadNoPermission) }
                defer { root.stopAccessingSecurityScopedResource() }
                let remote = Self.cloudRecordFolder(cloudFolder, in: root)
                jsonData = try Data(contentsOf: remote.appendingPathComponent(record.jsonName))
                try Task.checkCancellation()
                let remoteAudio = remote.appendingPathComponent(record.audioName)
                audioURL = folder.appendingPathComponent("\(record.id.uuidString).\(record.audioName.split(separator: ".").last ?? "mp3")")
                if !FileManager.default.fileExists(atPath: audioURL.path) {
                    let stagingURL = folder.appendingPathComponent(UUID().uuidString).appendingPathExtension("download")
                    defer { try? FileManager.default.removeItem(at: stagingURL) }
                    try FileManager.default.copyItem(at: remoteAudio, to: stagingURL)
                    try Task.checkCancellation()
                    do {
                        try FileManager.default.moveItem(at: stagingURL, to: audioURL)
                    } catch CocoaError.fileWriteFileExists {
                        // A second open may have finished caching this record first.
                    }
                }
            } else {
                jsonData = try Data(contentsOf: folder.appendingPathComponent(record.jsonName))
            }
            try Task.checkCancellation()
            let transcript = try JSONDecoder().decode(Transcript.self, from: jsonData)
            try Task.checkCancellation()
            let fingerprint = CloudTranslations.fingerprint(jsonData)
            let cacheURL = Self.translationCacheURL(for: fingerprint)
            return LoadedRecording(transcript: transcript, player: try AVAudioPlayer(contentsOf: audioURL),
                                   translationFingerprint: fingerprint, translationCacheURL: cacheURL,
                                   cachedTranslations: CloudTranslations.validated(
                                       Self.readCachedTranslations(at: cacheURL), segmentCount: transcript.segments.count
                                   ))
        }
        let recording = try await withTaskCancellationHandler {
            try await loader.value
        } onCancel: {
            loader.cancel()
        }
        try Task.checkCancellation()
        setAudio(recording.player)
        translationCacheURL = recording.translationCacheURL
        translationFingerprint = recording.translationFingerprint
        cachedTranslations = recording.cachedTranslations
        transcript = recording.transcript
        var current = record
        if current.cloudFolder != nil {
            current.transcriptRevision = recording.transcript.metadata?.transcript_revision
            if current.transcriptRevision != record.transcriptRevision {
                selectedRecord = current
                if let index = cloudRecords.firstIndex(where: { $0.recordingKey == current.recordingKey }) {
                    cloudRecords[index].transcriptRevision = current.transcriptRevision
                }
            }
        }
        openRecord = current
        marks = Self.localMarks(for: current, fingerprint: recording.translationFingerprint)
        Task { await synchronizeMarks() }
        nowPlayingArtwork = recordingArtwork(for: record)
        if let position = listeningProgress.resumePosition(for: current), position < recording.player.duration {
            recording.player.currentTime = position
            currentSegment = segmentIndex(at: position, in: recording.transcript.segments)
        }
        updateCurrentChapter(at: recording.player.currentTime)
        startSentenceRepeat()
        if record.cloudFolder != nil { Task { await synchronizeOpenTranslations() } }
    }

    private func setAudio(_ player: AVAudioPlayer) {
        player.enableRate = true
        player.rate = rate
        player.delegate = playbackEndObserver
        audio = player
    }

    private func startProgressTimer() {
        guard progressTimer == nil else { return }
        let interval = markPlayback != nil ? 0.01 : (sentencePlaybackMode == .continuous ? 0.15 : 0.05)
        let timer = Timer(timeInterval: interval, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated { self?.refreshPlaybackPosition() }
        }
        RunLoop.main.add(timer, forMode: .common)
        progressTimer = timer
    }

    private func stopProgressTimer() {
        progressTimer?.invalidate()
        progressTimer = nil
    }

    private func registerRemoteCommands() {
        guard remoteCommandTargets.isEmpty else { return }
        let center = MPRemoteCommandCenter.shared()
        let commands: [(MPRemoteCommand, @MainActor (ReaderModel) -> Void)] = [
            (center.playCommand, { $0.resumePlayback() }),
            (center.pauseCommand, { $0.pausePlayback() }),
            (center.togglePlayPauseCommand, { $0.togglePlayback() }),
            (center.nextTrackCommand, { $0.playNextRecording() }),
        ]
        for (command, action) in commands {
            let target = command.addTarget { [weak self] _ in
                guard let self else { return .noActionableNowPlayingItem }
                Task { @MainActor in
                    guard self.hasStartedPlayback else { return }
                    action(self)
                }
                return .success
            }
            remoteCommandTargets.append((command, target))
        }
    }

    private func playNextRecording() {
        guard let openRecord, let next = nextRecord(after: openRecord) else { return }
        selectRecording(next, autoplay: true)
    }

    private func updateNextTrackCommand() {
        guard !remoteCommandTargets.isEmpty else { return }
        MPRemoteCommandCenter.shared().nextTrackCommand.isEnabled =
            hasStartedPlayback && openRecord.flatMap { nextRecord(after: $0) } != nil
    }

    private func updateNowPlayingInfo() {
        guard hasStartedPlayback, let audio else { return }
        var info: [String: Any] = [
            MPMediaItemPropertyTitle: title,
            MPMediaItemPropertyPlaybackDuration: audio.duration,
            MPNowPlayingInfoPropertyElapsedPlaybackTime: audio.currentTime,
            MPNowPlayingInfoPropertyPlaybackRate: audio.isPlaying ? Double(audio.rate) : 0.0,
            MPNowPlayingInfoPropertyMediaType: MPNowPlayingInfoMediaType.audio.rawValue,
        ]
        if let nowPlayingArtwork {
            info[MPMediaItemPropertyArtwork] = nowPlayingArtwork
        }
        if let segments = transcript?.segments,
           let index = segmentIndex(at: audio.currentTime, in: segments) {
            let segment = segments[index]
            let sentence = segment.text.split(whereSeparator: \.isNewline).joined(separator: " ")
                .trimmingCharacters(in: .whitespacesAndNewlines)
            if !sentence.isEmpty {
                info[MPMediaItemPropertyArtist] = sentence
            }
        }
        MPNowPlayingInfoCenter.default().nowPlayingInfo = info
    }

    func stopPlayback() {
        saveListeningProgress()
        stopProgressTimer()
        audio?.delegate = nil
        audio?.stop()
        audio = nil
        openRecord = nil
        nowPlayingArtwork = nil
        if hasStartedPlayback {
            MPNowPlayingInfoCenter.default().nowPlayingInfo = nil
            hasStartedPlayback = false
        }
        updateNextTrackCommand()
        if playing { playing = false }
        if currentSegment != nil { currentSegment = nil }
        if currentChapter != nil { currentChapter = nil }
        sentenceRepeat = nil
        markPlayback = nil
        markPlaybackNotice = nil
        selectedMark = nil
    }

    func saveListeningProgress(allowStart: Bool = false, sync: Bool = true) {
        guard let audio, let openRecord, hasStartedPlayback || allowStart else { return }
        let position = audio.currentTime
        guard position.isFinite, position < audio.duration, position > 0 || allowStart else { return }
        listeningProgress.save(for: openRecord, position: position)
        lastProgressWrite = ProcessInfo.processInfo.systemUptime
        if sync { publishListeningProgress(for: openRecord) }
    }

    private nonisolated static func recordsDirectory() -> URL {
        let url = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask)[0].appendingPathComponent("Records", isDirectory: true)
        try? FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
        return url
    }

    private nonisolated static func translationCacheURL(for fingerprint: String) -> URL {
        recordsDirectory().appendingPathComponent("Translations", isDirectory: true)
            .appendingPathComponent("\(fingerprint).zh-Hans.json")
    }

    private nonisolated static func readCachedTranslations(at url: URL) -> [Int: String] {
        guard let data = try? Data(contentsOf: url) else { return [:] }
        return (try? JSONDecoder().decode([Int: String].self, from: data)) ?? [:]
    }

    func saveTranslations(_ translations: [Int: String], for record: SavedRecord) throws {
        try Task.checkCancellation()
        guard openRecord?.isSameRecording(as: record) == true, let translationCacheURL else {
            throw CancellationError()
        }
        try applyTranslations(cachedTranslations.merging(translations) { existing, _ in existing },
                              at: translationCacheURL, for: record)
        if record.cloudFolder != nil { Task { await synchronizeOpenTranslations() } }
    }

    @Published private(set) var marks = TranscriptMarks() {
        didSet {
            let previous = visibleMarks
            visibleMarks = marks.visible
            partsByTime = Dictionary(grouping: visibleMarks.flatMap { $0 }, by: \.time)
            if visibleMarks != previous {
                if let selectedMark, !visibleMarks.contains(selectedMark) { self.selectedMark = nil }
                if markPlayback != nil { stopMarkPlayback() }
                markPlaybackNotice = nil
            }
        }
    }
    private(set) var visibleMarks: [[MarkPart]] = []
    private(set) var partsByTime: [Int: [MarkPart]] = [:]

    private var markKey: String? {
        guard let record = openRecord, let fingerprint = translationFingerprint else { return nil }
        return Self.markKey(for: record, fingerprint: fingerprint)
    }

    private static func markKey(for record: SavedRecord, fingerprint: String) -> String {
        return "marks.v1." + CloudTranslations.fingerprint(Data(record.storageKey.utf8)) + "." + fingerprint
    }

    private static func localMarks(for record: SavedRecord, fingerprint: String) -> TranscriptMarks {
        guard let data = UserDefaults.standard.data(forKey: markKey(for: record, fingerprint: fingerprint)),
              let saved = try? TranscriptMarks.decode(data) else { return TranscriptMarks() }
        return saved
    }

    private func updateCloudMarkCounts(
        for cloudRecords: [SavedRecord], snapshots: [UUID: (fingerprint: String, shared: TranscriptMarks)]
    ) {
        var counts = markCounts
        for record in self.cloudRecords { counts.removeValue(forKey: record.storageKey) }
        for record in cloudRecords {
            guard let snapshot = snapshots[record.id] else { continue }
            var merged = Self.localMarks(for: record, fingerprint: snapshot.fingerprint)
            merged.merge(snapshot.shared)
            counts[record.storageKey] = merged.visible.count
        }
        markCounts = counts
    }

    func editMarks(_ change: (inout TranscriptMarks) -> Void) {
        var next = marks
        change(&next)
        guard next != marks else { return }
        storeMarks(next)
        Task { await synchronizeMarks() }
    }

    private func storeMarks(_ next: TranscriptMarks) {
        guard let key = markKey, let record = openRecord else { return }
        do {
            UserDefaults.standard.set(try JSONEncoder().encode(next), forKey: key)
            marks = next
            markCounts[record.storageKey] = visibleMarks.count
        } catch { self.error = "无法保存标记" }
    }

    func synchronizeMarks() async {
        guard let record = openRecord, let folder = record.cloudFolder, let fingerprint = translationFingerprint,
              let key = markKey, let bookmark = UserDefaults.standard.data(forKey: "icloudFolderBookmark") else { return }
        let local = marks, device = progressDeviceID
        do {
            let incoming = try await Task.detached(priority: .utility) {
                var stale = false
                let root = try URL(resolvingBookmarkData: bookmark, options: .withoutUI,
                                   relativeTo: nil, bookmarkDataIsStale: &stale)
                guard root.startAccessingSecurityScopedResource() else { throw CocoaError(.fileReadNoPermission) }
                defer { root.stopAccessingSecurityScopedResource() }
                return try local.synchronize(folder: Self.cloudRecordFolder(folder, in: root),
                                             fingerprint: fingerprint, device: device)
            }.value
            guard key == markKey, bookmark == UserDefaults.standard.data(forKey: "icloudFolderBookmark") else { return }
            var merged = marks
            merged.merge(incoming)
            if marks != merged { storeMarks(merged) }
            else { markCounts[record.storageKey] = visibleMarks.count }
        } catch { NSLog("Mark sync failed: %@", error.localizedDescription) }
    }

    func synchronizeOpenTranslations() async {
        guard let record = openRecord, let folder = record.cloudFolder, let translationCacheURL,
              let fingerprint = translationFingerprint, let transcript,
              let bookmark = UserDefaults.standard.data(forKey: "icloudFolderBookmark"),
              syncingTranslations.insert(record.storageKey).inserted else { return }
        defer { syncingTranslations.remove(record.storageKey) }
        let local = cachedTranslations
        let count = transcript.segments.count
        let deviceID = progressDeviceID
        do {
            let incoming = try await Task.detached(priority: .utility) {
                var stale = false
                let root = try URL(resolvingBookmarkData: bookmark, options: .withoutUI,
                                   relativeTo: nil, bookmarkDataIsStale: &stale)
                guard root.startAccessingSecurityScopedResource() else { throw CocoaError(.fileReadNoPermission) }
                defer { root.stopAccessingSecurityScopedResource() }
                return try CloudTranslations.synchronize(
                    folder: Self.cloudRecordFolder(folder, in: root), fingerprint: fingerprint,
                    deviceID: deviceID, local: local, segmentCount: count
                )
            }.value
            guard !Task.isCancelled, openRecord?.isSameRecording(as: record) == true,
                  self.translationCacheURL == translationCacheURL,
                  UserDefaults.standard.data(forKey: "icloudFolderBookmark") == bookmark else { return }
            let merged = cachedTranslations.merging(incoming) { _, shared in shared }
            if merged != cachedTranslations {
                try applyTranslations(merged, at: translationCacheURL, for: record)
            }
        } catch {
            NSLog("Translation sync failed: %@", error.localizedDescription)
        }
    }

    private func applyTranslations(_ translations: [Int: String], at translationCacheURL: URL, for record: SavedRecord) throws {
        try FileManager.default.createDirectory(at: translationCacheURL.deletingLastPathComponent(), withIntermediateDirectories: true)
        try JSONEncoder().encode(translations).write(to: translationCacheURL, options: .atomic)
        cachedTranslations = translations
        if let index = records.firstIndex(where: { $0.isSameRecording(as: record) }), records[index].hasTranslation != true {
            records[index].hasTranslation = true
        }
        if let index = cloudRecords.firstIndex(where: { $0.isSameRecording(as: record) }), cloudRecords[index].hasTranslation != true {
            cloudRecords[index].hasTranslation = true
        }
    }

    private func loadRecords() {
        let directory = Self.recordsDirectory()
        let url = directory.appendingPathComponent("records.json")
        if let data = try? Data(contentsOf: url), let saved = try? JSONDecoder().decode([SavedRecord].self, from: data) {
            var counts: [String: Int] = [:]
            records = saved.map { record in
                let transcriptURL = directory.appendingPathComponent(record.jsonName)
                guard let transcriptData = try? Data(contentsOf: transcriptURL) else { return record }
                let fingerprint = CloudTranslations.fingerprint(transcriptData)
                counts[record.storageKey] = Self.localMarks(for: record, fingerprint: fingerprint).visible.count
                guard record.hasTranslation != true || record.bbcEpisodeID == nil,
                      let transcript = try? JSONDecoder().decode(Transcript.self, from: transcriptData) else {
                    return record
                }
                var updated = record
                updated.hasTranslation = transcript.hasTranslation || !Self.readCachedTranslations(at: Self.translationCacheURL(for: fingerprint)).isEmpty
                updated.bbcEpisodeID = transcript.metadata?.bbc_episode.map { $0.id ?? "" }
                updated.bbcProgrammeSlug = transcript.metadata?.bbc_episode?.programme
                return updated
            }
            markCounts = counts
        }
    }

    private func saveImportedPairIfReady() {
        guard let (jsonSourceName, jsonData) = importedJSON, let (audioURL, _) = importedAudio else { return }
        do {
            let id = UUID()
            let jsonName = "\(id.uuidString).json"
            let audioName = audioURL.lastPathComponent
            let jsonURL = Self.recordsDirectory().appendingPathComponent(jsonName)
            try jsonData.write(to: jsonURL, options: .atomic)
            let transcript = try JSONDecoder().decode(Transcript.self, from: jsonData)
            let episode = transcript.metadata?.bbc_episode
            let record = SavedRecord(
                id: id, title: episode?.title ?? transcript.metadata?.title
                    ?? URL(fileURLWithPath: jsonSourceName).deletingPathExtension().lastPathComponent,
                jsonName: jsonName, audioName: audioName, addedAt: Date(), hasTranslation: transcript.hasTranslation,
                bbcEpisodeID: episode.map { $0.id ?? "" }, bbcProgrammeSlug: episode?.programme,
                explicitPublishedDate: transcript.metadata?.publishedDate
            )
            records.insert(record, at: 0)
            try JSONEncoder().encode(records).write(to: Self.recordsDirectory().appendingPathComponent("records.json"), options: .atomic)
            importedJSON = nil
            importedAudio = nil
        } catch { self.error = "保存记录失败：\(error.localizedDescription)" }
    }

    func playAllMarks(count: Int, wholeSentence: Bool) {
        guard let audio, let segments = transcript?.segments else { return }
        let indices = Dictionary(grouping: segments.indices, by: { markTime(segments[$0].start) })
        func resolveSpans(_ parts: [MarkPart], wholeSentence: Bool) -> [MarkPlayback.Span]? {
            let spans = parts.compactMap { part -> MarkPlayback.Span? in
                let matches = (indices[part.time] ?? []).compactMap { index -> MarkPlayback.Span? in
                    let segment = segments[index]
                    guard let bounds = segment.markedAudioRange(
                        part, translation: segment.translation ?? cachedTranslations[index], wholeSentence: wholeSentence
                    ), bounds.lowerBound < audio.duration else { return nil }
                    return .init(time: bounds.lowerBound..<min(bounds.upperBound, audio.duration), segment: index)
                }
                return matches.count == 1 ? matches.first : nil
            }
            return spans.count == parts.count ? spans : nil
        }
        let startRow = selectedMark.flatMap { visibleMarks.firstIndex(of: $0) } ?? 0
        var startIndex = 0
        let entries = visibleMarks.enumerated().compactMap { row, parts -> MarkPlayback.Entry? in
            var ranges = resolveSpans(parts, wholeSentence: wholeSentence)
            let useSentence = wholeSentence && ranges != nil
            if ranges == nil && wholeSentence {
                ranges = resolveSpans(parts, wholeSentence: false)
            }
            guard let spans = ranges else { return nil }
            var merged: [MarkPlayback.Span] = []
            let leadIn = useSentence ? 0 : MarkPlayback.leadIn
            let tail = useSentence ? 0 : MarkPlayback.tail
            for var span in spans.sorted(by: { $0.time.lowerBound < $1.time.lowerBound }) {
                let start = max(0, span.time.lowerBound - leadIn)
                span.time = start..<min(audio.duration, span.time.upperBound + tail)
                if let previous = merged.last,
                   span.time.lowerBound <= previous.time.upperBound {
                    merged[merged.count - 1].time = previous.time.lowerBound..<max(previous.time.upperBound, span.time.upperBound)
                } else {
                    merged.append(span)
                }
            }
            if row < startRow { startIndex += 1 }
            return .init(parts: parts, spans: merged)
        }
        let skipped = visibleMarks.count - entries.count
        markPlaybackNotice = skipped > 0 ? "\(skipped) 条标记缺少精确的播放范围，已跳过。" : nil
        guard entries.indices.contains(startIndex) else { return }
        selectedMark = nil
        sentenceRepeat = nil
        markPlayback = MarkPlayback(entries: entries, count: min(99, max(1, count)), index: startIndex)
        stopProgressTimer()
        playMarkSpan()
    }

    private func playMarkSpan() {
        guard let audio, let span = markPlayback?.current else { return }
        audio.currentTime = span.time.lowerBound
        currentSegment = span.segment
        updateCurrentChapter(at: audio.currentTime)
        if !resumePlayback() { stopMarkPlayback() }
    }

    func stopMarkPlayback() {
        guard markPlayback != nil else { return }
        markPlayback = nil
        pausePlayback()
        startSentenceRepeat()
    }

    func playSegment(at index: Int, restart: Bool = false, textOffset: Int? = nil, textLength: Int = 1) {
        guard let audio else { error = "请先导入对应的音频文件"; return }
        guard let segments = transcript?.segments, segments.indices.contains(index) else { return }
        stopMarkPlayback()
        let segment = segments[index]
        let wordStart = textOffset.flatMap { segment.wordPlaybackStart(at: $0, length: textLength) }
        if !restart && !segment.hasWordTimings && currentSegment == index && audio.isPlaying {
            pausePlayback()
            return
        }
        audio.currentTime = wordStart ?? segment.start
        updateCurrentChapter(at: audio.currentTime)
        audio.enableRate = true
        audio.rate = rate
        startSentenceRepeat(selected: index, start: wordStart)
        if resumePlayback() { currentSegment = index }
    }

    func adjacentSentence(by step: Int) -> Int? {
        guard let audio, let segments = transcript?.segments else { return nil }
        let time = audio.currentTime
        let playable = segments.indices.filter {
            segments[$0].start >= 0 && min(segments[$0].end, audio.duration) > segments[$0].start
        }
        if step > 0 {
            return playable.first { segments[$0].start > time }
        }
        guard let latest = playable.lastIndex(where: { segments[$0].start <= time }) else { return nil }
        let index = playable[latest]
        if time > segments[index].end { return index }
        return latest > 0 ? playable[latest - 1] : nil
    }

    var playableChapters: [Transcript.Chapter] {
        guard let audio else { return [] }
        return (transcript?.chapters ?? []).filter {
            $0.start >= 0 && $0.start < audio.duration && $0.end > $0.start
        }.sorted { $0.start < $1.start }
    }

    @discardableResult
    func jump(to chapter: Transcript.Chapter) -> Int? {
        seekPlayback(to: chapter.start)
    }

    @discardableResult
    func seekPlayback(to time: TimeInterval) -> Int? {
        guard let audio, let segments = transcript?.segments, time.isFinite else { return nil }
        if markPlayback != nil {
            markPlayback = nil
            stopProgressTimer()
            if audio.isPlaying { startProgressTimer() }
        }
        let position = min(max(0, time), max(0, audio.duration - 0.01))
        audio.currentTime = position
        startSentenceRepeat()
        updateCurrentChapter(at: position)
        let target = segmentIndex(at: position, in: segments)
        currentSegment = target
        saveListeningProgress(allowStart: true)
        updateNowPlayingInfo()
        return target
    }

    private func updateCurrentChapter(at time: TimeInterval) {
        let chapter = playableChapters.last { $0.start <= time && time < $0.end }
        if currentChapter != chapter { currentChapter = chapter }
    }

    func togglePlayback() {
        guard let audio else { error = "请先导入音频文件"; return }
        if audio.isPlaying { pausePlayback() }
        else { resumePlayback() }
    }

    @discardableResult
    private func resumePlayback() -> Bool {
        guard let audio else { return false }
        if !audio.isPlaying {
            let session = AVAudioSession.sharedInstance()
            do {
                try session.setCategory(.playback, mode: .default)
                try session.setActive(true)
            } catch {
                self.error = "无法启用 iPhone 音频：\(error.localizedDescription)"
                return false
            }
            registerRemoteCommands()
            guard audio.play() else {
                error = "音频无法启动，请重新导入音频文件"
                return false
            }
        }
        playing = true
        hasStartedPlayback = true
        updateNextTrackCommand()
        saveListeningProgress(allowStart: true)
        startProgressTimer()
        updateNowPlayingInfo()
        return true
    }

    fileprivate func pausePlayback() {
        audio?.pause()
        saveListeningProgress()
        stopProgressTimer()
        playing = false
        updateNowPlayingInfo()
    }

    fileprivate func yieldPlaybackToNarration() {
        if loadingRecord {
            recordLoadTask?.cancel()
            endTrackTransition()
            loadingRecord = false
            selectedRecord = nil
        }
        if playing { pausePlayback() }
        MPRemoteCommandCenter.shared().nextTrackCommand.isEnabled = false
        for (command, target) in remoteCommandTargets { command.removeTarget(target) }
        remoteCommandTargets.removeAll()
        if hasStartedPlayback {
            MPNowPlayingInfoCenter.default().nowPlayingInfo = nil
            hasStartedPlayback = false
        }
    }

    func setPlaybackRate(_ newRate: Float) {
        if let audio {
            audio.enableRate = true
            audio.rate = newRate
            updateNowPlayingInfo()
        }
    }

    private func startSentenceRepeat(selected: Int? = nil, start: TimeInterval? = nil) {
        sentenceRepeat = nil
        guard markPlayback == nil, sentencePlaybackMode != .continuous,
              let audio, let segments = transcript?.segments else { return }
        let time = audio.currentTime
        let playable = segments.indices.filter { min(segments[$0].end, audio.duration) > segments[$0].start }
        let index: Int?
        if let selected {
            index = playable.contains(selected) ? selected : nil
        } else {
            index = playable.last { segments[$0].start <= time && time < segments[$0].end }
                ?? playable.first { segments[$0].start >= time }
        }
        if let index { sentenceRepeat = SentenceRepeatProgress(index: index, start: start) }
    }

    private func refreshPlaybackPosition(reachedFileEnd: Bool = false) {
        guard let audio else { return }
        let isPlaying = audio.isPlaying
        let time = audio.currentTime
        if var queue = markPlayback {
            let end = queue.current.time.upperBound
            if reachedFileEnd || (isPlaying && time >= end) {
                audio.pause()
                if queue.advance() {
                    markPlayback = queue
                    playMarkSpan()
                } else {
                    audio.currentTime = end
                    stopMarkPlayback()
                }
            } else if !isPlaying {
                pausePlayback()
            }
            return
        }
        if var repeatProgress = sentenceRepeat, let segments = transcript?.segments,
           segments.indices.contains(repeatProgress.index) {
            let segment = segments[repeatProgress.index]
            if time >= min(segment.end, audio.duration) || reachedFileEnd {
                let next = segments.indices.dropFirst(repeatProgress.index + 1)
                    .first { min(segments[$0].end, audio.duration) > segments[$0].start }
                if repeatProgress.finishPass(mode: sentencePlaybackMode, nextIndex: next) {
                    let start = repeatProgress.start ?? segments[repeatProgress.index].start
                    audio.currentTime = start
                    if audio.isPlaying || audio.play() {
                        sentenceRepeat = repeatProgress
                        if !playing { playing = true }
                        startProgressTimer()
                        currentSegment = repeatProgress.index
                        updateCurrentChapter(at: start)
                        updateNowPlayingInfo()
                        return
                    }
                }
                sentenceRepeat = nil
            }
        }
        if playing != isPlaying {
            playing = isPlaying
            updateNowPlayingInfo()
        }
        guard isPlaying else {
            stopProgressTimer()
            if reachedFileEnd, let openRecord {
                listeningProgress.save(for: openRecord, position: audio.duration, completed: true)
                publishListeningProgress(for: openRecord)
                audio.currentTime = 0
                startSentenceRepeat()
                updateNowPlayingInfo()
                if sequentialPlaybackEnabled {
                    playNextRecording()
                }
            } else {
                saveListeningProgress()
            }
            return
        }
        updateCurrentChapter(at: time)
        if ProcessInfo.processInfo.systemUptime - lastProgressWrite >= 2 {
            saveListeningProgress(sync: false)
        }
        guard let segments = transcript?.segments else { return }
        let index = sentenceRepeat?.index ?? segmentIndex(at: time, in: segments)
        if currentSegment != index {
            currentSegment = index
            updateNowPlayingInfo()
        }
    }

    private func segmentIndex(at time: TimeInterval, in segments: [Transcript.Segment]) -> Int? {
        segments.indices.last { segments[$0].start <= time && time < segments[$0].end }
            ?? segments.indices.first { segments[$0].start >= time }
            ?? segments.indices.last
    }
}

private enum LibraryTab: String, CaseIterable {
    case recordings = "转写记录"
    case notes = "笔记"
}

struct ReaderView: View {
    @Environment(\.scenePhase) private var scenePhase
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @StateObject private var model = ReaderModel()
    @StateObject private var notes = NotesLibraryModel()
    @State private var bookSelection: BookSelection?
    @State private var noteHistory: [NoteLocation] = []
    @State private var editingNote: LibraryNote?
    @State private var sidebarTab = LibraryTab.recordings
    @State private var showRecords = false
    @State private var showWideSidebar = true
    @State private var showingNote = false
    @State private var drawerProgress: CGFloat = 0

    private var pageBackground: Color {
        Color(uiColor: .systemBackground)
    }

    private var drawerBackground: Color {
        Color(uiColor: .secondarySystemBackground)
    }

    private var shouldLoadNotes: Bool {
        scenePhase == .active && (showingNote || (showRecords && sidebarTab == .notes))
    }

    var body: some View {
        GeometryReader { geometry in
            if UIDevice.current.userInterfaceIdiom == .pad && geometry.size.width >= 760 {
                HStack(spacing: 0) {
                    if showWideSidebar {
                        librarySidebar(persistent: true)
                            .frame(width: min(320, geometry.size.width * 0.34))
                            .background(drawerBackground.ignoresSafeArea(edges: .vertical))
                        Divider()
                    }
                    listeningHome(persistentSidebar: true)
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                        .background(pageBackground)
                }
                .onAppear { setRecordsVisible(false) }
            } else {
                compactLayout(width: min(360, geometry.size.width * 0.78))
            }
        }
        .task(id: shouldLoadNotes) {
            if shouldLoadNotes { await notes.reload() }
        }
        .task(id: scenePhase) {
            guard scenePhase == .active else { return }
            if !model.refreshingCloudRecords { model.refreshCloudRecords() }
            while !Task.isCancelled {
                if !model.waitingForCloudContinuation {
                    await model.synchronizeListeningProgress()
                    async let marks: Void = model.synchronizeMarks()
                    async let statuses: Void = model.synchronizeLearningStatuses()
                    await model.synchronizeOpenTranslations()
                    await marks
                    await statuses
                }
                do { try await Task.sleep(for: .seconds(15)) }
                catch { return }
            }
        }
        .onChange(of: model.selectedRecord == nil ? model.continuationRecord : nil, initial: true) { _, record in
            if model.selectedRecord == nil, !showingNote, bookSelection == nil, let record {
                model.selectRecording(record)
            }
        }
        .onChange(of: scenePhase) { _, phase in
            if phase != .active { model.saveListeningProgress() }
        }
    }

    private func compactLayout(width: CGFloat) -> some View {
        let visibleWidth = width * drawerProgress
        let corner = 32 * drawerProgress
        let pageShape = UnevenRoundedRectangle(topLeadingRadius: corner, bottomLeadingRadius: corner)
        return ZStack(alignment: .leading) {
            librarySidebar()
                .frame(width: width)
                .background(drawerBackground.ignoresSafeArea(edges: .vertical))
                .animation(nil, value: showRecords)
                .allowsHitTesting(showRecords)
                .accessibilityHidden(!showRecords)
                .accessibilityAction(.escape) { setRecordsVisible(false) }

            listeningHome()
                .background(pageBackground.ignoresSafeArea())
                .allowsHitTesting(drawerProgress == 0)
                .accessibilityHidden(showRecords)
                .overlay {
                    if showRecords || drawerProgress > 0 {
                        Color.black.opacity(0.025 * Double(drawerProgress))
                            .ignoresSafeArea()
                            .contentShape(Rectangle())
                            .onTapGesture { setRecordsVisible(false) }
                            .gesture(drawerGesture(width: width, opening: false))
                            .allowsHitTesting(showRecords)
                            .accessibilityHidden(true)
                    }
                }
                .mask {
                    pageShape.ignoresSafeArea(edges: .vertical)
                }
                .background {
                    if drawerProgress > 0 {
                        // Cast the shadow from the card shape, not the scrolling content.
                        pageShape
                            .fill(pageBackground)
                            .shadow(color: .black.opacity(0.18 * Double(drawerProgress)),
                                    radius: 16, x: -7, y: 0)
                            .ignoresSafeArea(edges: .vertical)
                            .allowsHitTesting(false)
                            .accessibilityHidden(true)
                    }
                }
                .offset(x: visibleWidth)
        }
        .overlay(alignment: .leading) {
            if !showRecords {
                Color.clear
                    .frame(width: 24)
                    .frame(maxHeight: .infinity)
                    .contentShape(Rectangle())
                    .gesture(drawerGesture(width: width, opening: true))
                    .accessibilityHidden(true)
            }
        }
        .coordinateSpace(name: "readerDrawer")
    }

    private func librarySidebar(persistent: Bool = false) -> some View {
        VStack(spacing: 0) {
            HStack(spacing: 10) {
                Picker("资料类型", selection: $sidebarTab) {
                    ForEach(LibraryTab.allCases, id: \.self) { tab in
                        Text(tab.rawValue).tag(tab)
                    }
                }
                .pickerStyle(.segmented)

                if !persistent {
                    Button { setRecordsVisible(false) } label: {
                        Image(systemName: "xmark")
                            .font(.footnote.weight(.semibold))
                            .frame(width: 44, height: 44)
                            .background(.primary.opacity(0.07), in: Circle())
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("关闭侧栏")
                }
            }
            .padding(.horizontal, 14)
            .padding(.bottom, 8)

            ZStack {
                RecordPicker(model: model, selectedRecord: model.selectedRecord) { record in
                    if model.selectedRecord?.isSameRecording(as: record) != true {
                        model.selectRecording(record)
                    }
                    showingNote = false
                    bookSelection = nil
                    setRecordsVisible(false)
                }
                .opacity(sidebarTab == .recordings ? 1 : 0)
                .allowsHitTesting(sidebarTab == .recordings)
                .accessibilityHidden(sidebarTab != .recordings)

                ReadingLibrarySidebar(model: notes, selection: showingNote ? noteHistory.last : nil,
                                      selectedBookRowID: bookSelection?.rowID,
                                      isActive: (persistent || showRecords) && sidebarTab == .notes) { target in
                    if noteHistory.last?.path != target.path { noteHistory = [target] }
                    model.yieldPlaybackToNarration()
                    bookSelection = nil
                    showingNote = true
                    setRecordsVisible(false)
                } resetSelection: {
                    noteHistory = []
                    bookSelection = nil
                } selectBook: { book, rowID in
                    model.yieldPlaybackToNarration()
                    showingNote = false
                    bookSelection = BookSelection(book: book, rowID: rowID)
                    setRecordsVisible(false)
                }
                .opacity(sidebarTab == .notes ? 1 : 0)
                .allowsHitTesting(sidebarTab == .notes)
                .accessibilityHidden(sidebarTab != .notes)
            }
        }
        .task(id: persistent && sidebarTab == .notes && scenePhase == .active) {
            if persistent && sidebarTab == .notes && scenePhase == .active { await notes.reload() }
        }
    }

    private func listeningHome(persistentSidebar: Bool = false) -> some View {
        let selectedBook = bookSelection?.book
        let showingTranscript = !showingNote && selectedBook == nil && model.selectedRecord != nil
        let sidebarButton = Button {
            if persistentSidebar {
                withAnimation(reduceMotion ? nil : .default) { showWideSidebar.toggle() }
            } else {
                setRecordsVisible(true)
            }
        } label: {
            Image(systemName: "sidebar.left")
                .frame(minWidth: 44, minHeight: 44)
                .contentShape(Rectangle())
        }
        .accessibilityLabel(persistentSidebar && showWideSidebar ? "关闭侧栏" : "打开侧栏")

        return NavigationStack {
            ZStack {
                transcriptHome(persistentSidebar: persistentSidebar, sidebarButton: sidebarButton)
                    .opacity(showingNote || selectedBook != nil ? 0 : 1)
                    .allowsHitTesting(!showingNote && selectedBook == nil)
                    .accessibilityHidden(showingNote || selectedBook != nil)

                if let selectedBook {
                    switch selectedBook {
                    case let .epub(book):
                        EbookReadingView(book: book).id(book.summary.id)
                    case let .pdf(book):
                        NotesPDFReader(book: book).id(book.snapshot)
                    }
                } else if showingNote {
                    noteHome(persistentSidebar: persistentSidebar)
                }
            }
            .navigationTitle(selectedBook?.title ?? (showingNote ? "笔记" : ""))
            .navigationBarTitleDisplayMode(.inline)
            .toolbar(showingTranscript ? .hidden : .visible, for: .navigationBar)
            .toolbarBackground(pageBackground, for: .navigationBar)
            .toolbarBackground(.visible, for: .navigationBar)
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    sidebarButton
                }
                if showingNote && noteHistory.count > 1 {
                    ToolbarItem(placement: .topBarTrailing) {
                        Button { noteHistory.removeLast() } label: {
                            Label("返回上一条笔记", systemImage: "arrow.uturn.backward")
                        }
                    }
                }
                if showingNote, let location = noteHistory.last, let note = notes.note(at: location) {
                    ToolbarItem(placement: .topBarTrailing) {
                        Button("编辑") { editingNote = note }
                    }
                }
            }
            .sheet(item: $editingNote) { note in
                NoteEditorView(note: note, library: notes)
            }
        }
    }

    private func transcriptHome(persistentSidebar: Bool, sidebarButton: some View) -> some View {
        Group {
            if let selectedRecord = model.selectedRecord {
                TranscriptReaderPage(record: selectedRecord, model: model, sidebarButton: sidebarButton)
                    .id(selectedRecord)
            } else if model.waitingForCloudContinuation {
                ProgressView("正在查找上次听读的记录…")
            } else {
                ContentUnavailableView {
                    Label("开始听读", systemImage: "waveform")
                } actions: {
                    Button("选择转写记录") {
                        sidebarTab = .recordings
                        if persistentSidebar { showWideSidebar = true }
                        else { setRecordsVisible(true) }
                    }
                    .buttonStyle(.borderedProminent)
                }
            }
        }
    }

    @ViewBuilder private func noteHome(persistentSidebar: Bool) -> some View {
        if let current = noteHistory.last, let note = notes.note(at: current) {
            NoteReadingView(note: note, initialAnchor: current.anchor) { target in
                guard notes.note(at: target) != nil else { return false }
                if target != current { noteHistory.append(target) }
                return true
            }
            .id(note.markdown)
            .id(current)
        } else if showingNote {
            ContentUnavailableView {
                Label(noteHistory.isEmpty ? "选择一条笔记" : "无法读取笔记", systemImage: "doc")
            } actions: {
                Button("打开笔记列表") {
                    sidebarTab = .notes
                    if persistentSidebar { showWideSidebar = true }
                    else { setRecordsVisible(true) }
                }
                .buttonStyle(.borderedProminent)
            }
        }
    }

    private func setRecordsVisible(_ visible: Bool) {
        withAnimation(reduceMotion ? nil : .easeOut(duration: 0.23)) {
            showRecords = visible
            drawerProgress = visible ? 1 : 0
        }
    }

    private func drawerGesture(width: CGFloat, opening: Bool) -> some Gesture {
        DragGesture(minimumDistance: 12, coordinateSpace: .named("readerDrawer"))
            .onChanged { value in
                let horizontal = value.translation.width
                guard drawerProgress != (opening ? 0 : 1)
                        || abs(horizontal) > abs(value.translation.height) * 1.3 else { return }
                let start: CGFloat = opening ? 0 : 1
                drawerProgress = min(1, max(0, start + horizontal / max(width, 1)))
            }
            .onEnded { value in
                let direction: CGFloat = opening ? 1 : -1
                let distance = direction * value.translation.width
                let projected = direction * value.predictedEndTranslation.width
                let moved = abs(value.translation.width) > abs(value.translation.height) * 1.3
                    && distance >= 24 && projected >= min(90, width * 0.28)
                setRecordsVisible(moved ? opening : !opening)
            }
    }
}

private struct BookSelection {
    let book: LibraryBook
    let rowID: String
}

private struct RecordPicker: View {
    @ObservedObject var model: ReaderModel
    let selectedRecord: SavedRecord?
    let select: (SavedRecord) -> Void
    @State private var showImporter = false
    @State private var showFolderImporter = false
    @State private var folder: [String] = []
    @State private var reviewOnly = false

    var body: some View {
        let library = model.listeningLibrary
        let currentFolder = (0...folder.count).reversed().lazy.map { Array(folder.prefix($0)) }
            .first(where: library.contains) ?? []
        let folders = reviewOnly ? [] : library.folders[currentFolder, default: []]
        let records = reviewOnly
            ? SavedRecord.newestEpisodesFirst(library.orderedRecordings().filter { model.learningStatus(for: $0) == .review })
            : library.recordings[currentFolder, default: []]
        VStack(spacing: 0) {
            Toggle("只显示待复习", isOn: $reviewOnly)
                .font(.subheadline)
                .tint(.teal)
                .padding(.horizontal, 18)
                .frame(minHeight: 44)
            Divider()
            if !reviewOnly, let title = currentFolder.last {
                Button {
                    folder = Array(currentFolder.dropLast())
                } label: {
                    HStack(spacing: 10) {
                        Image(systemName: "chevron.backward")
                            .font(.subheadline.weight(.semibold))
                            .accessibilityHidden(true)
                        Text(title)
                            .font(.subheadline.weight(.semibold))
                            .lineLimit(1)
                        Spacer(minLength: 0)
                    }
                    .padding(.horizontal, 18)
                    .frame(minHeight: 44)
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel("返回\(currentFolder.dropLast().last ?? "转写记录")")
                .accessibilityHint("当前文件夹：\(title)")
                Divider()
            }
            List {
                if let error = model.error { Text(error).foregroundStyle(.red).font(.footnote) }
                if folders.isEmpty && records.isEmpty {
                    if model.refreshingCloudRecords {
                        ProgressView("正在读取 iCloud 记录…")
                    } else if reviewOnly {
                        ContentUnavailableView("没有待复习的记录", systemImage: "list.bullet")
                    } else if !currentFolder.isEmpty {
                        ContentUnavailableView("此文件夹为空", systemImage: "folder")
                    } else {
                        ContentUnavailableView("暂无转写记录", systemImage: "icloud",
                                               description: Text("连接 iCloud Drive/声迹 文件夹，或导入转写。"))
                    }
                }
                ForEach(folders, id: \.self) { path in folderRow(path) }
                ForEach(records, id: \.storageKey) { record in recordRow(record) }
            }
            .id(reviewOnly ? ["", "待复习"] : currentFolder)
            .listStyle(.plain)
            .scrollContentBackground(.hidden)

            HStack(spacing: 10) {
                Button { showImporter = true } label: {
                    Label("导入转写", systemImage: "plus")
                        .font(.subheadline.weight(.semibold))
                        .padding(.horizontal, 14)
                        .frame(minHeight: 44)
                        .background(Color.teal.opacity(0.15), in: Capsule())
                }
                .buttonStyle(.plain)
                Spacer(minLength: 0)
                Menu {
                    Button("刷新记录", systemImage: "arrow.clockwise") { model.refreshCloudRecords() }
                    Button("连接 iCloud 文件夹", systemImage: "icloud") { showFolderImporter = true }
                } label: {
                    Image(systemName: "ellipsis")
                        .frame(width: 44, height: 44)
                        .background(.primary.opacity(0.07), in: Circle())
                }
                .accessibilityLabel("更多记录操作")
            }
            .padding(.horizontal, 18)
            .padding(.top, 10)
            .padding(.bottom, 4)
        }
        .onChange(of: currentFolder) { _, resolved in
            if folder != resolved { folder = resolved }
        }
        .fileImporter(isPresented: $showImporter, allowedContentTypes: [.json, .audio, .mp3], allowsMultipleSelection: true) { result in
            switch result { case .success(let urls): model.importFiles(urls); case .failure(let e): model.error = e.localizedDescription }
        }
        .fileImporter(isPresented: $showFolderImporter, allowedContentTypes: [.folder], allowsMultipleSelection: false) { result in
            switch result { case .success(let urls): if let url = urls.first { model.connectCloudFolder(url) }; case .failure(let e): model.error = e.localizedDescription }
        }
    }

    private func folderRow(_ path: [String]) -> some View {
        Button {
            folder = path
        } label: {
            HStack(spacing: 10) {
                Image(systemName: "folder")
                    .foregroundStyle(.teal)
                    .accessibilityHidden(true)
                Text(path.last ?? "")
                    .font(.body.weight(.medium))
                    .multilineTextAlignment(.leading)
                Spacer(minLength: 8)
                Image(systemName: "chevron.forward")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(.secondary)
                    .accessibilityHidden(true)
            }
            .frame(minHeight: 44)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .listRowInsets(EdgeInsets(top: 0, leading: 18, bottom: 0, trailing: 18))
        .listRowBackground(Color.clear)
        .listRowSeparator(.hidden)
        .accessibilityHint("打开文件夹")
    }

    private func recordRow(_ record: SavedRecord) -> some View {
        let isSelected = selectedRecord?.isSameRecording(as: record) == true
        let markCount = model.markCount(for: record)
        let status = model.learningStatus(for: record)
        return Button {
            select(record)
        } label: {
            HStack(alignment: .top, spacing: 12) {
                VStack(alignment: .leading, spacing: 3) {
                    HStack(alignment: .firstTextBaseline, spacing: 6) {
                        Text(record.title)
                            .font(.body.weight(.medium))
                            .foregroundStyle(.primary)
                            .multilineTextAlignment(.leading)
                            .lineLimit(2)
                            .fixedSize(horizontal: false, vertical: true)
                        if record.hasTranslation == true {
                            Text("译")
                                .font(.caption2.weight(.semibold))
                                .foregroundStyle(.teal)
                                .padding(.horizontal, 6)
                                .padding(.vertical, 2)
                                .background(Color.teal.opacity(0.12), in: Capsule())
                                .fixedSize()
                                .accessibilityLabel("含译文")
                        }
                        if markCount > 0 {
                            Text(markCount.formatted())
                                .font(.caption2.weight(.semibold))
                                .foregroundStyle(.teal)
                                .padding(.horizontal, 6)
                                .padding(.vertical, 2)
                                .background(Color.teal.opacity(0.12), in: Capsule())
                                .fixedSize()
                                .accessibilityLabel("\(markCount) 条标记")
                        }
                    }
                    HStack {
                        if let date = record.publishedDate {
                            Text(date.formatted(Date.FormatStyle(date: .abbreviated, time: .omitted, timeZone: .gmt)))
                        } else {
                            Text(record.addedAt, format: .dateTime.year().month().day().hour().minute())
                        }
                        status.dot
                        Text(model.progressLabel(for: record))
                    }
                    .font(.caption)
                    .foregroundStyle(.secondary)
                }
                Spacer(minLength: 0)
                if isSelected {
                    Image(systemName: "checkmark").font(.caption.weight(.semibold)).foregroundStyle(.teal)
                }
            }
            .padding(.horizontal, 10)
            .padding(.vertical, 6)
            .frame(minHeight: 44)
            .background {
                if isSelected {
                    RoundedRectangle(cornerRadius: 10).fill(Color.teal.opacity(0.10))
                }
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .listRowInsets(EdgeInsets(top: 0, leading: 8, bottom: 0, trailing: 8))
        .listRowBackground(Color.clear)
        .listRowSeparator(.hidden)
        .accessibilityValue("学习状态，\(status.title)")
        .accessibilityAddTraits(isSelected ? .isSelected : [])
    }
}

private struct TranscriptReaderPage<SidebarButton: View>: View {
    private let followDelay: Duration = .seconds(5)

    let record: SavedRecord
    @ObservedObject var model: ReaderModel
    let sidebarButton: SidebarButton
    @AppStorage("playFromClickedWord") private var playFromClickedWord = true
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    private var isLoading: Bool { model.loadingRecord }
    private var loadError: String? { model.recordLoadError }
    @State private var activeTextSelection: SelectableTranscriptText.Coordinator?
    @State private var selectionScroll: SelectableTranscriptText.Coordinator?
    @State private var stationarySegment: Int?
    @State private var followsPlayback = true
    @State private var scrollInteraction = TranscriptScrollProbe.Interaction()
    @State private var scrollActivity = 0
    @State private var visibleSegments: Set<Int> = []
    @State private var showMarks = false
    @State private var showChapters = false
    @State private var showWorksheet = false
    @State private var transcriptLaidOut = false
    @State private var pendingChapter: Transcript.Chapter?

    private var followedSegment: Int? {
        guard followsPlayback, transcriptLaidOut, activeTextSelection == nil, selectionScroll == nil,
              !showChapters, pendingChapter == nil, model.currentSegment != stationarySegment else { return nil }
        return model.currentSegment
    }

    private var followResumeRequest: Int? {
        guard !followsPlayback, model.playing, transcriptLaidOut,
              activeTextSelection == nil, selectionScroll == nil,
              !showMarks, !showChapters, pendingChapter == nil, !showWorksheet else { return nil }
        return scrollActivity
    }

    private var header: some View {
        let episode = model.transcript?.metadata?.bbc_episode
        let worksheet = episode?.worksheet
        let links = episode?.links ?? []

        return VStack(alignment: .leading, spacing: 0) {
            HStack(alignment: .top, spacing: 8) {
                sidebarButton
                    .buttonStyle(.plain)

                Text(record.title)
                    .font(.title2.weight(.bold))
                    .fixedSize(horizontal: false, vertical: true)
                    .frame(minHeight: 44, alignment: .leading)
                    .accessibilityAddTraits(.isHeader)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }

            HStack(spacing: 8) {
                ScrollView(.horizontal) {
                    HStack(spacing: 12) {
                        if worksheet != nil {
                            Button { showWorksheet = true } label: {
                                bbcActionLabel("BBC 练习题")
                            }
                        }
                        if !links.isEmpty {
                            Menu {
                                ForEach(links, id: \.label) { resource in
                                    Link(resource.label, destination: resource.url)
                                }
                            } label: {
                                bbcActionLabel("BBC 资料")
                            }
                        }
                    }
                }
                .scrollIndicators(.hidden)
                .scrollBounceBehavior(.basedOnSize, axes: .horizontal)
                .frame(maxWidth: .infinity, alignment: .leading)

                Menu {
                    Picker("学习状态", selection: Binding(
                        get: { model.learningStatus(for: record) },
                        set: { model.setLearningStatus($0, for: record) }
                    )) {
                        ForEach(ListeningStatus.allCases, id: \.self) { status in
                            Text(status.title).tag(status)
                        }
                    }
                } label: {
                    let status = model.learningStatus(for: record)
                    HStack(spacing: 5) {
                        status.dot
                        Text(status.title)
                    }
                        .font(.caption.weight(.semibold))
                        .fixedSize()
                        .frame(minHeight: 44)
                        .contentShape(Rectangle())
                }
                .accessibilityLabel("学习状态")
                .accessibilityValue(model.learningStatus(for: record).title)

                Button { showMarks = true } label: {
                    Label("标记", systemImage: model.visibleMarks.isEmpty ? "bookmark" : "bookmark.fill")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(Color.accentColor)
                        .fixedSize()
                        .padding(.horizontal, 8)
                        .padding(.vertical, 4)
                        .background(Color.accentColor.opacity(0.10), in: Capsule())
                        .frame(minWidth: 44, minHeight: 44)
                        .contentShape(Rectangle())
                }
                .accessibilityValue("\(model.visibleMarks.count) 条")
                .disabled(isLoading || loadError != nil)
            }
            .buttonStyle(.plain)
        }
        .padding(.horizontal, 12)
        .padding(.top, 8)
        .frame(maxWidth: 720)
        .sheet(isPresented: $showWorksheet) {
            if let worksheet {
                BBCWorksheetPreview(source: worksheet)
            }
        }
    }

    private func bbcActionLabel(_ title: LocalizedStringKey) -> some View {
        Text(title)
            .font(.caption)
            .foregroundStyle(.secondary)
            .fixedSize()
            .frame(minWidth: 44, minHeight: 44, alignment: .leading)
            .contentShape(Rectangle())
    }

    var body: some View {
        VStack(spacing: 8) {
            header
            if isLoading {
                ProgressView("正在打开音频…")
                    .frame(maxHeight: .infinity)
            } else if let loadError {
                ContentUnavailableView {
                    Label("无法打开记录", systemImage: "exclamationmark.circle")
                } description: {
                    Text(loadError)
                } actions: {
                    Button("重试") { model.selectRecording(record) }
                }
            } else if let transcript = model.transcript {
                if #available(iOS 18.0, *) {
                    TranscriptTranslationControl(record: record, model: model, transcript: transcript)
                }
                let chapters = model.playableChapters
                if !chapters.isEmpty {
                    Button { showChapters = true } label: {
                        HStack(spacing: 10) {
                            Image(systemName: "list.bullet")
                            Text(model.currentChapter?.title ?? "章节").lineLimit(1)
                            Spacer(minLength: 0)
                            Image(systemName: "chevron.down")
                        }
                        .font(.subheadline.weight(.medium))
                        .padding(.horizontal, 12)
                        .frame(minHeight: 44)
                        .background(.primary.opacity(0.06), in: RoundedRectangle(cornerRadius: 10))
                    }
                    .buttonStyle(.plain)
                    .padding(.horizontal)
                    .accessibilityLabel("章节")
                    .accessibilityValue(model.currentChapter?.title ?? "")
                }
                ScrollViewReader { proxy in
                    ScrollView {
                        LazyVStack(spacing: 4) {
                            ForEach(transcript.segments.indices, id: \.self) { index in
                                let segment = transcript.segments[index]
                                VStack(alignment: .leading, spacing: 5) {
                                    Button {
                                        tapSegment(at: index)
                                    } label: {
                                        HStack(spacing: 5) {
                                            Image(systemName: "play.fill")
                                                .imageScale(.small)
                                            Text(playbackClock(segment.start))
                                                .monospacedDigit()
                                        }
                                        .font(.caption.weight(.medium))
                                        .foregroundStyle(model.currentSegment == index ? Color.accentColor : .secondary)
                                        .frame(minWidth: 44, minHeight: 44, alignment: .leading)
                                        .contentShape(Rectangle())
                                    }
                                    .buttonStyle(.plain)
                                    .accessibilityLabel("从 \(playbackClock(segment.start)) 播放此句")
                                    selectableText(segment.text, at: index, time: markTime(segment.start))
                                    if let translation = segment.translation ?? model.cachedTranslations[index] {
                                        selectableText(translation, at: index, time: markTime(segment.start), isTranslation: true)
                                    }
                                }
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .padding(.horizontal, 14)
                                .padding(.bottom, 14)
                                .background {
                                    RoundedRectangle(cornerRadius: 14)
                                        .fill(model.currentSegment == index ? Color.accentColor.opacity(0.12) : Color.clear)
                                        .contentShape(Rectangle())
                                        .onTapGesture { tapSegment(at: index) }
                                        .accessibilityHidden(true)
                                }
                                .onGeometryChange(for: Bool.self) { geometry in
                                    guard let viewport = geometry.bounds(of: .scrollView) else { return false }
                                    let row = CGRect(origin: .zero, size: geometry.size)
                                    return row.intersection(viewport).height > 0
                                } action: { isVisible in
                                    if isVisible {
                                        visibleSegments.insert(index)
                                    } else {
                                        visibleSegments.remove(index)
                                    }
                                }
                                .onDisappear { visibleSegments.remove(index) }
                            }
                        }
                        .padding(.horizontal, 8)
                        .frame(maxWidth: 704)
                        .frame(maxWidth: .infinity)
                        .background { TranscriptScrollProbe(interaction: scrollInteraction).allowsHitTesting(false) }
                        .onGeometryChange(for: CGFloat.self) { geometry in
                            return geometry.frame(in: .scrollView).minY
                        } action: { _ in
                            if !followsPlayback { scrollActivity += 1 }
                        }
                    }
                    .modifier(TranscriptManualScroll {
                        followsPlayback = false
                        scrollActivity += 1
                    })
                    .onGeometryChange(for: Bool.self) { geometry in
                        geometry.size.height > 0
                    } action: { ready in
                        transcriptLaidOut = ready
                    }
                    .onChange(of: model.currentSegment) { _, index in
                        if index != stationarySegment { stationarySegment = nil }
                    }
                    .task(id: followedSegment) {
                        guard let index = followedSegment else { return }
                        await Task.yield()
                        guard !Task.isCancelled, followedSegment == index else { return }
                        withAnimation(reduceMotion ? nil : .easeInOut(duration: 0.2)) { proxy.scrollTo(index, anchor: .center) }
                    }
                    .task(id: followResumeRequest) {
                        guard let request = followResumeRequest else { return }
                        do {
                            repeat {
                                while scrollInteraction.isActive {
                                    try await Task.sleep(for: .milliseconds(100))
                                }
                                try await Task.sleep(for: followDelay)
                            } while scrollInteraction.isActive
                            guard !Task.isCancelled, followResumeRequest == request else { return }
                            resumeFollowing(using: proxy)
                        } catch {
                            return
                        }
                    }
                    .overlay(alignment: .bottomTrailing) {
                        if !followsPlayback, let index = model.currentSegment,
                           !visibleSegments.contains(index) {
                            Button("回到播放位置", systemImage: "location.fill") {
                                activeTextSelection?.dismissSelection()
                                resumeFollowing(using: proxy)
                            }
                            .font(.subheadline.weight(.semibold))
                            .buttonStyle(.borderedProminent)
                            .padding(12)
                        }
                    }
                    .sheet(isPresented: $showMarks) {
                        MarkList(model: model) { part in
                            showMarks = false
                            activeTextSelection?.dismissSelection()
                            if let index = transcript.segments.firstIndex(where: { markTime($0.start) == part.time }) {
                                let selection = playFromClickedWord && part.type == .original
                                    ? part.range(in: transcript.segments[index].text) : nil
                                stationarySegment = index
                                model.playSegment(at: index, restart: true, textOffset: selection?.location,
                                                  textLength: selection?.length ?? 1)
                                proxy.scrollTo(index, anchor: .center)
                            }
                        }
                        .presentationDetents([.medium, .large])
                    }
                    .sheet(isPresented: $showChapters, onDismiss: {
                        guard let chapter = pendingChapter else { return }
                        pendingChapter = nil
                        activeTextSelection?.dismissSelection()
                        if let index = model.jump(to: chapter) {
                            stationarySegment = index
                            withAnimation(reduceMotion ? nil : .easeInOut(duration: 0.2)) { proxy.scrollTo(index, anchor: .center) }
                        }
                    }) {
                        NavigationStack {
                            List(chapters.indices, id: \.self) { index in
                                let chapter = chapters[index]
                                let selected = chapter == model.currentChapter
                                Button {
                                    pendingChapter = chapter
                                    showChapters = false
                                } label: {
                                    HStack(spacing: 12) {
                                        Text(chapter.title)
                                            .foregroundStyle(selected ? Color.accentColor : Color.primary)
                                        Spacer()
                                        Text(playbackClock(chapter.start))
                                            .font(.caption.monospacedDigit())
                                            .foregroundStyle(.secondary)
                                        if selected {
                                            Image(systemName: "checkmark")
                                                .foregroundStyle(Color.accentColor)
                                                .accessibilityHidden(true)
                                        }
                                    }
                                    .contentShape(Rectangle())
                                }
                                .buttonStyle(.plain)
                                .accessibilityAddTraits(selected ? .isSelected : [])
                            }
                            .navigationTitle("章节")
                            .navigationBarTitleDisplayMode(.inline)
                            .toolbar {
                                ToolbarItem(placement: .confirmationAction) {
                                    Button("完成") { showChapters = false }
                                }
                            }
                        }
                        .presentationDetents([.medium, .large])
                    }
                    .safeAreaInset(edge: .bottom, spacing: 0) {
                        playbackControls(using: proxy, hasSentences: !transcript.segments.isEmpty)
                    }
                }
            }
        }
    }

    private func selectableText(_ text: String, at index: Int, time: Int, isTranslation: Bool = false) -> some View {
        let kind: MarkPart.Kind = isTranslation ? .translation : .original
        let parts = model.partsByTime[time, default: []].filter { $0.type == kind }
        return SelectableTranscriptText(
            text: text,
            highlights: parts.compactMap { $0.range(in: text) },
            mark: { range in
                let selected = (text as NSString).substring(with: range)
                let trimmed = selected.trimmingCharacters(in: .whitespacesAndNewlines)
                guard !trimmed.isEmpty else { return }
                let offset = range.location + (selected as NSString).range(of: trimmed).location
                model.editMarks { $0.add(MarkPart(time: time, type: kind, start: offset, text: trimmed)) }
            },
            style: isTranslation ? .subheadline : .body,
            color: isTranslation ? .secondaryLabel : .label,
            play: { offset in
                tapSegment(at: index, textOffset: playFromClickedWord && !isTranslation ? offset : nil)
            },
            selectionChanged: { coordinator, isSelected in
                if isSelected {
                    activeTextSelection = coordinator
                    followsPlayback = false
                } else if activeTextSelection === coordinator {
                    stationarySegment = model.currentSegment
                    activeTextSelection = nil
                }
            },
            selectionScrollChanged: { coordinator, scrolling in
                if scrolling {
                    selectionScroll = coordinator
                } else if selectionScroll === coordinator {
                    stationarySegment = model.currentSegment
                    selectionScroll = nil
                }
            }
        )
    }

    private func playbackControls(using proxy: ScrollViewProxy, hasSentences: Bool) -> some View {
        VStack(spacing: 0) {
            Divider()
            VStack(spacing: 0) {
                if let duration = model.audioDuration {
                    TranscriptPlaybackProgress(model: model, duration: duration) { position in
                        activeTextSelection?.dismissSelection()
                        model.seekPlayback(to: position)
                        resumeFollowing(using: proxy)
                    }
                }
                if let status = model.markPlaybackStatus {
                    Text(status)
                        .font(.caption.monospacedDigit())
                        .foregroundStyle(.secondary)
                }
                HStack(spacing: 4) {
                    Menu {
                        Picker("播放速度", selection: $model.rate) {
                            ForEach([Float(0.5), 0.75, 1, 1.25, 1.5, 2], id: \.self) { rate in
                                Text("\(rate, specifier: "%g")×").tag(rate)
                            }
                        }
                    } label: {
                        Text("\(model.rate, specifier: "%g")×")
                            .font(.subheadline.weight(.semibold))
                            .monospacedDigit()
                            .frame(minWidth: 48, minHeight: 44)
                            .contentShape(Rectangle())
                    }
                    .accessibilityLabel("播放速度")
                    .accessibilityValue(Text("\(model.rate, specifier: "%g") 倍"))
                    .onChange(of: model.rate) { _, rate in model.setPlaybackRate(rate) }

                    Spacer(minLength: 0)
                    playbackStepButton("上一句", markTitle: "上一条标记", icon: "backward.end.fill", step: -1,
                                   using: proxy, enabled: hasSentences)
                    Button {
                        model.togglePlayback()
                    } label: {
                        Image(systemName: model.playing ? "pause.fill" : "play.fill")
                            .font(.title3.weight(.semibold))
                            .frame(width: 50, height: 50)
                            .foregroundStyle(Color(uiColor: .systemBackground))
                            .background(Color(uiColor: .label), in: Circle())
                            .contentShape(Circle())
                    }
                    .accessibilityLabel(model.playing ? "暂停" : "播放")
                    playbackStepButton("下一句", markTitle: "下一条标记", icon: "forward.end.fill", step: 1,
                                   using: proxy, enabled: hasSentences)
                    Spacer(minLength: 0)

                    Menu {
                        Picker("单句播放次数", selection: $model.sentencePlaybackMode) {
                            ForEach(SentencePlaybackMode.allCases, id: \.self) { mode in
                                Text(mode.label).tag(mode)
                            }
                        }
                        Divider()
                        Toggle("点击单词从该词播放", isOn: $playFromClickedWord)
                        Toggle("顺序播放下一条", isOn: $model.sequentialPlaybackEnabled)
                    } label: {
                        Image(systemName: "repeat")
                            .font(.body.weight(.medium))
                            .foregroundStyle(model.sentencePlaybackMode == .continuous ? Color.primary : .accentColor)
                            .frame(minWidth: 48, minHeight: 44)
                            .contentShape(Rectangle())
                    }
                    .accessibilityLabel("播放设置")
                    .accessibilityValue(model.sentencePlaybackMode.label)
                }
                .buttonStyle(.plain)
            }
            .padding(.horizontal, 16)
            .padding(.top, 2)
            .padding(.bottom, 6)
            .frame(maxWidth: 540)
            .frame(maxWidth: .infinity)
        }
        .background(.bar)
    }

    private func playbackStepButton(_ title: String, markTitle: String, icon: String, step: Int,
                                    using proxy: ScrollViewProxy, enabled: Bool) -> some View {
        let playingMarks = model.activeMark != nil
        return Button {
            if playingMarks {
                model.stepMark(by: step)
            } else {
                stepSentence(by: step, using: proxy)
            }
        } label: {
            Image(systemName: icon)
                .font(.body.weight(.semibold))
                .frame(minWidth: 44, minHeight: 44)
                .contentShape(Rectangle())
        }
        .accessibilityLabel(playingMarks ? markTitle : title)
        .disabled(playingMarks ? !model.canStepMark(by: step) : !enabled)
    }

    private func stepSentence(by step: Int, using proxy: ScrollViewProxy) {
        guard let index = model.adjacentSentence(by: step) else { return }
        activeTextSelection?.dismissSelection()
        model.playSegment(at: index, restart: true)
        resumeFollowing(using: proxy)
    }

    private func resumeFollowing(using proxy: ScrollViewProxy) {
        stationarySegment = model.currentSegment
        followsPlayback = true
        if let index = model.currentSegment {
            withAnimation(reduceMotion ? nil : .easeInOut(duration: 0.2)) { proxy.scrollTo(index, anchor: .center) }
        }
    }

    private func tapSegment(at index: Int, textOffset: Int? = nil) {
        if let activeTextSelection {
            activeTextSelection.dismissSelection()
            return
        }
        followsPlayback = false
        scrollActivity += 1
        model.playSegment(at: index, textOffset: textOffset)
    }
}

private struct TranscriptPlaybackProgress: View {
    @ObservedObject var model: ReaderModel
    let duration: TimeInterval
    let seek: (TimeInterval) -> Void
    @State private var draftPosition: TimeInterval?

    var body: some View {
        TimelineView(.animation(minimumInterval: 0.25, paused: !model.playing || draftPosition != nil)) { _ in
            let position = draftPosition ?? model.playbackPosition
            HStack(spacing: 10) {
                Text(playbackClock(position))
                    .accessibilityHidden(true)
                Slider(value: Binding(
                    get: { min(max(0, draftPosition ?? model.playbackPosition), duration) },
                    set: { value in
                        if draftPosition != nil { draftPosition = value }
                        else { seek(value) }
                    }
                ), in: 0...duration) { editing in
                    if editing {
                        draftPosition = model.playbackPosition
                    } else if let draftPosition {
                        seek(draftPosition)
                        self.draftPosition = nil
                    }
                }
                .accessibilityLabel("播放进度")
                .accessibilityValue("\(playbackClock(position)) / \(playbackClock(duration))")
                Text(playbackClock(duration))
                    .accessibilityHidden(true)
            }
            .font(.caption.monospacedDigit())
            .foregroundStyle(.secondary)
            .frame(minHeight: 34)
        }
    }
}

private struct TranscriptManualScroll: ViewModifier {
    let onScroll: () -> Void

    func body(content: Content) -> some View {
        if #available(iOS 18.0, *) {
            content.onScrollPhaseChange { _, phase in
                if phase == .interacting || phase == .decelerating { onScroll() }
            }
        } else {
            content.simultaneousGesture(DragGesture().onChanged { value in
                if abs(value.translation.height) > abs(value.translation.width) { onScroll() }
            })
        }
    }
}

private struct TranscriptScrollProbe: UIViewRepresentable {
    @MainActor
    final class Interaction {
        weak var scrollView: UIScrollView?

        var isActive: Bool {
            guard let scrollView else { return false }
            return scrollView.isTracking || scrollView.isDragging || scrollView.isDecelerating
        }
    }

    final class ProbeView: UIView {
        var interaction: Interaction?

        override func didMoveToWindow() {
            super.didMoveToWindow()
            guard window != nil else { return }
            var ancestor = superview
            while let view = ancestor, !(view is UIScrollView) { ancestor = view.superview }
            interaction?.scrollView = ancestor as? UIScrollView
        }
    }

    let interaction: Interaction

    func makeUIView(context: Context) -> ProbeView {
        let view = ProbeView()
        view.interaction = interaction
        return view
    }

    func updateUIView(_ uiView: ProbeView, context: Context) {}
}

@available(iOS 18.0, *)
private struct TranscriptTranslationControl: View {
    let record: SavedRecord
    @ObservedObject var model: ReaderModel
    let transcript: Transcript
    @State private var configuration: TranslationSession.Configuration?
    @State private var total = 0
    @State private var completed = 0
    @State private var errorMessage: String?

    private var missingIndices: [Int] {
        transcript.segments.indices.filter { index in
            let segment = transcript.segments[index]
            return segment.translation == nil && model.cachedTranslations[index] == nil
                && !segment.text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        }
    }

    var body: some View {
        Group {
            if configuration != nil {
                ProgressView(value: Double(completed), total: Double(total)) {
                    Text(completed == 0 ? "正在准备翻译…" : "正在翻译 \(completed)/\(total) 段")
                }
            } else if !missingIndices.isEmpty {
                Button("翻译本篇", systemImage: "translate") {
                    let sample = transcript.segments.prefix(24).map(\.text).joined(separator: " ")
                    let source = NLLanguageRecognizer.dominantLanguage(for: sample)
                        .map { Locale.Language(identifier: $0.rawValue) }
                    total = missingIndices.count
                    completed = 0
                    configuration = .init(source: source, target: Locale.Language(identifier: "zh-Hans"))
                }
                .buttonStyle(.bordered)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
        .font(.subheadline)
        .padding(.horizontal)
        .translationTask(configuration) { session in
            await translate(using: session)
        }
        .alert("翻译未完成", isPresented: Binding(
            get: { errorMessage != nil },
            set: { if !$0 { errorMessage = nil } }
        )) {
            Button("好", role: .cancel) { errorMessage = nil }
        } message: {
            Text(errorMessage ?? "")
        }
    }

    @MainActor
    private func translate(using session: TranslationSession) async {
        defer { configuration = nil }
        let pending = missingIndices
        completed = total - pending.count
        let batchSize = 24
        do {
            for offset in stride(from: 0, to: pending.count, by: batchSize) {
                try Task.checkCancellation()
                let next = pending.dropFirst(offset).prefix(batchSize)
                let batch = next.filter { model.cachedTranslations[$0] == nil }
                completed += next.count - batch.count
                guard !batch.isEmpty else { continue }
                let requests = batch.map { index in
                    TranslationSession.Request(sourceText: transcript.segments[index].text, clientIdentifier: String(index))
                }
                let responses = try await session.translations(from: requests)
                var translations: [Int: String] = [:]
                for response in responses {
                    guard let index = response.clientIdentifier.flatMap(Int.init), batch.contains(index) else { continue }
                    let text = response.targetText.trimmingCharacters(in: .whitespacesAndNewlines)
                    if !text.isEmpty { translations[index] = text }
                }
                if !translations.isEmpty {
                    try model.saveTranslations(translations, for: record)
                    completed += translations.count
                }
            }
            if completed < total {
                errorMessage = "有些段落未返回译文，可以再次点击「翻译本篇」补译。"
            }
        } catch {
            if !Task.isCancelled, !(error is CancellationError) {
                errorMessage = error.localizedDescription
            }
        }
    }
}

private func markTime(_ seconds: Double) -> Int {
    Int((seconds * 1000).rounded(.toNearestOrEven))
}

private struct MarkList: View {
    @ObservedObject var model: ReaderModel
    let jump: (MarkPart) -> Void
    @Environment(\.dismiss) private var dismiss
    @AppStorage("markWholeSentence") private var wholeSentence = false
    @AppStorage("markRepeatCount") private var repeatCount = 3

    var body: some View {
        NavigationStack {
            List {
                if !model.visibleMarks.isEmpty {
                    Section {
                        Picker("播放范围", selection: $wholeSentence) {
                            Text("仅听标记").tag(false)
                            Text("听所在整句").tag(true)
                        }
                        .disabled(model.markPlaybackStatus != nil)
                        HStack(spacing: 0) {
                            Text("每条标记 \(repeatCount) 遍")
                                .monospacedDigit()
                            Spacer(minLength: 8)
                            repeatButton("减少播放次数", icon: "minus", change: -1)
                            repeatButton("增加播放次数", icon: "plus", change: 1)
                        }
                        .buttonStyle(.borderless)
                    }
                }
                ForEach(model.visibleMarks, id: \.self) { parts in
                    Button {
                        model.selectedMark = parts
                        jump(parts[0])
                    } label: {
                        VStack(alignment: .leading, spacing: 5) {
                            Text(playbackClock(Double(parts[0].time) / 1000)).font(.caption.monospacedDigit())
                            Text(parts.map(\.text).joined(separator: " "))
                                .foregroundStyle((model.activeMark ?? model.selectedMark) == parts ? Color.accentColor : .primary)
                        }
                    }
                    .swipeActions {
                        Button("取消标记", role: .destructive) { model.editMarks { $0.remove(parts) } }
                    }
                }
            }
            .overlay {
                if model.visibleMarks.isEmpty {
                    ContentUnavailableView("暂无标记", systemImage: "bookmark",
                                           description: Text("长按字幕选中文字，再点“标记”。"))
                }
            }
            .safeAreaInset(edge: .bottom, spacing: 0) {
                if !model.visibleMarks.isEmpty {
                    playbackBar
                }
            }
            .navigationTitle("标记 (\(model.visibleMarks.count))")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { Button("完成") { dismiss() } }
        }
    }

    private var playbackBar: some View {
        VStack(spacing: 0) {
            Divider()
            VStack(spacing: 0) {
                if let status = model.markPlaybackStatus {
                    Text(status)
                        .font(.caption.monospacedDigit())
                        .foregroundStyle(.secondary)
                    HStack(spacing: 4) {
                        playbackButton("上一条标记", icon: "backward.end.fill") { model.stepMark(by: -1) }
                            .disabled(!model.canStepMark(by: -1))
                        playbackButton(model.playing ? "暂停" : "继续播放",
                                       icon: model.playing ? "pause.fill" : "play.fill") { model.togglePlayback() }
                        playbackButton("下一条标记", icon: "forward.end.fill") { model.stepMark(by: 1) }
                            .disabled(!model.canStepMark(by: 1))
                        playbackButton("停止标记播放", icon: "stop.fill") { model.stopMarkPlayback() }
                    }
                } else {
                    Button { model.playAllMarks(count: repeatCount, wholeSentence: wholeSentence) } label: {
                        Label("播放所有标记", systemImage: "play.fill")
                            .frame(minHeight: 44)
                            .contentShape(Rectangle())
                    }
                    .disabled(model.audioDuration == nil)
                }
                if let notice = model.markPlaybackNotice {
                    Text(notice)
                        .font(.footnote)
                        .foregroundStyle(.secondary)
                }
            }
            .buttonStyle(.borderless)
            .frame(maxWidth: .infinity)
            .padding(.horizontal, 16)
            .padding(.vertical, 4)
        }
        .background(.bar)
    }

    private func playbackButton(_ title: String, icon: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Image(systemName: icon)
                .frame(minWidth: 44, maxWidth: .infinity, minHeight: 44)
                .contentShape(Rectangle())
        }
        .accessibilityLabel(title)
    }

    private func repeatButton(_ title: String, icon: String, change: Int) -> some View {
        let newCount = repeatCount + change
        return Button {
            repeatCount = newCount
            model.setMarkRepeatCount(newCount)
        } label: {
            Image(systemName: icon)
                .frame(minWidth: 44, minHeight: 44)
                .contentShape(Rectangle())
        }
        .accessibilityLabel(title)
        .disabled(!(1...99).contains(newCount))
    }
}

private struct SelectableTranscriptText: UIViewRepresentable {
    let text: String
    let highlights: [NSRange]
    let mark: (NSRange) -> Void
    let style: UIFont.TextStyle
    let color: UIColor
    let play: (Int?) -> Void
    let selectionChanged: (Coordinator, Bool) -> Void
    let selectionScrollChanged: (Coordinator, Bool) -> Void

    func makeCoordinator() -> Coordinator {
        Coordinator(play: play, selectionChanged: selectionChanged, selectionScrollChanged: selectionScrollChanged)
    }

    func makeUIView(context: Context) -> UITextView {
        let view = UITextView()
        view.backgroundColor = .clear
        view.isEditable = false
        view.isSelectable = true
        view.isScrollEnabled = false
        view.textContainerInset = .zero
        view.textContainer.lineFragmentPadding = 0
        view.font = .preferredFont(forTextStyle: style)
        view.adjustsFontForContentSizeCategory = true
        view.textColor = color
        view.text = text
        view.delegate = context.coordinator
        context.coordinator.textView = view

        let tap = UITapGestureRecognizer(target: context.coordinator, action: #selector(Coordinator.playTapped(_:)))
        tap.delegate = context.coordinator
        tap.cancelsTouchesInView = false
        view.addGestureRecognizer(tap)
        return view
    }

    func updateUIView(_ view: UITextView, context: Context) {
        context.coordinator.play = play
        context.coordinator.selectionChanged = selectionChanged
        context.coordinator.selectionScrollChanged = selectionScrollChanged
        let coordinator = context.coordinator
        coordinator.mark = mark
        guard view.text != text || coordinator.highlights != highlights else { return }
        if view.text != text { view.text = text }
        coordinator.highlights = highlights
        let storage = view.textStorage
        storage.beginEditing()
        storage.removeAttribute(.backgroundColor, range: NSRange(location: 0, length: storage.length))
        for range in highlights {
            storage.addAttribute(.backgroundColor, value: UIColor.systemYellow.withAlphaComponent(0.42), range: range)
        }
        storage.endEditing()
    }

    func sizeThatFits(_ proposal: ProposedViewSize, uiView: UITextView, context: Context) -> CGSize? {
        guard let width = proposal.width, width.isFinite else { return nil }
        let size = uiView.sizeThatFits(CGSize(width: width, height: .greatestFiniteMagnitude))
        return CGSize(width: width, height: ceil(size.height))
    }

    static func dismantleUIView(_ view: UITextView, coordinator: Coordinator) {
        view.delegate = nil
        if coordinator.isSelected {
            // SwiftUI may dismantle a lazy row during a view update.
            DispatchQueue.main.async { coordinator.clearSelection() }
        }
    }

    final class Coordinator: NSObject, UITextViewDelegate, UIGestureRecognizerDelegate {
        weak var textView: UITextView?
        var highlights: [NSRange] = []
        var mark: ((NSRange) -> Void)?

        func textView(_ textView: UITextView, editMenuForTextIn range: NSRange,
                      suggestedActions: [UIMenuElement]) -> UIMenu? {
            guard range.length > 0 else { return nil }
            let source = textView.text
            let action = UIAction(title: "标记", image: UIImage(systemName: "bookmark")) { [weak self] _ in
                guard let self, self.textView?.text == source else { return }
                self.mark?(range)
                self.dismissSelection()
            }
            return UIMenu(children: [action] + suggestedActions)
        }

        private weak var scrollPan: UIPanGestureRecognizer?
        private var scrolling = false
        private(set) var isSelected = false
        var play: (Int?) -> Void
        var selectionChanged: (Coordinator, Bool) -> Void
        var selectionScrollChanged: (Coordinator, Bool) -> Void

        init(play: @escaping (Int?) -> Void, selectionChanged: @escaping (Coordinator, Bool) -> Void,
             selectionScrollChanged: @escaping (Coordinator, Bool) -> Void) {
            self.play = play
            self.selectionChanged = selectionChanged
            self.selectionScrollChanged = selectionScrollChanged
        }

        func textViewDidChangeSelection(_ textView: UITextView) {
            let selected = textView.selectedRange.length > 0
            if !selected {
                clearSelection()
            } else if !isSelected {
                isSelected = true
                if scrollPan == nil {
                    var ancestor = textView.superview
                    while let view = ancestor, !(view is UIScrollView) { ancestor = view.superview }
                    let pan = (ancestor as? UIScrollView)?.panGestureRecognizer
                    pan?.addTarget(self, action: #selector(scrollPanned(_:)))
                    scrollPan = pan
                }
                selectionChanged(self, true)
            }
        }

        func textViewDidEndEditing(_ textView: UITextView) {
            clearSelection()
        }

        func dismissSelection() {
            textView?.selectedTextRange = nil
            textView?.resignFirstResponder()
            clearSelection()
        }

        func clearSelection() {
            guard isSelected else { return }
            isSelected = false
            if !scrolling { stopObservingScroll() }
            selectionChanged(self, false)
        }

        private func stopObservingScroll() {
            scrollPan?.removeTarget(self, action: #selector(scrollPanned(_:)))
            scrollPan = nil
        }

        @objc private func scrollPanned(_ pan: UIPanGestureRecognizer) {
            switch pan.state {
            case .began where isSelected:
                // Only the transcript's own pan cancels selection. The text handles use UIKit's gestures.
                scrolling = true
                selectionScrollChanged(self, true)
                dismissSelection()
            case .ended, .cancelled, .failed:
                guard scrolling else { return }
                scrolling = false
                selectionScrollChanged(self, false)
                if !isSelected { stopObservingScroll() }
            default:
                break
            }
        }

        func gestureRecognizer(_ gestureRecognizer: UIGestureRecognizer, shouldReceive touch: UITouch) -> Bool {
            // A tap on selected text lets UIKit handle dismissal or reopen its menu.
            !isSelected
        }

        func gestureRecognizer(_ gestureRecognizer: UIGestureRecognizer,
                               shouldRecognizeSimultaneouslyWith otherGestureRecognizer: UIGestureRecognizer) -> Bool {
            otherGestureRecognizer.view === gestureRecognizer.view
        }

        @objc func playTapped(_ tap: UITapGestureRecognizer) {
            guard !isSelected, let view = textView else { return }
            let point = tap.location(in: view)
            let offset = view.characterRange(at: point).flatMap { range in
                view.firstRect(for: range).contains(point)
                    ? view.offset(from: view.beginningOfDocument, to: range.start) : nil
            }
            play(offset)
        }
    }
}
