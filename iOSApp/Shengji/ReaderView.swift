import SwiftUI
import AVFoundation
import UniformTypeIdentifiers

struct Transcript: Decodable {
    struct Segment: Decodable, Identifiable {
        let start: Double
        let end: Double
        let text: String
        var id: Int { Int(start * 1000) }
    }
    struct Metadata: Decodable { let duration_seconds: Double? }
    let metadata: Metadata?
    let segments: [Segment]
}

struct SavedRecord: Codable, Identifiable, Hashable {
    let id: UUID
    let title: String
    let jsonName: String
    let audioName: String
    let addedAt: Date
    var cloudFolder: String? = nil
}

@MainActor final class ReaderModel: ObservableObject {
    @Published var transcript: Transcript?
    @Published var title = "导入转写文件开始听读"
    @Published var error: String?
    @Published var currentSegment: Int?
    @Published var playing = false
    @Published var rate: Float = 1
    @Published var repeatEnabled = false
    @Published var repeatLimit: Int? = 1
    @Published var records: [SavedRecord] = []
    @Published var cloudRecords: [SavedRecord] = []
    @Published var cloudConnected = false
    private var audio: AVAudioPlayer?
    private var progressTimer: Timer?
    private var securityURLs: [URL] = []
    private var importedJSON: (Transcript, String, Data)?
    private var importedAudio: (URL, String)?
    private var repeatingSegment: Transcript.Segment?
    private var repeatPlays = 0

    init() { loadRecords(); refreshCloudRecords() }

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
        guard let data = UserDefaults.standard.data(forKey: "icloudFolderBookmark") else { return }
        do {
            var stale = false
            let root = try URL(resolvingBookmarkData: data, options: .withoutUI, relativeTo: nil, bookmarkDataIsStale: &stale)
            if stale { UserDefaults.standard.set(try root.bookmarkData(), forKey: "icloudFolderBookmark") }
            guard root.startAccessingSecurityScopedResource() else { throw CocoaError(.fileReadNoPermission) }
            defer { root.stopAccessingSecurityScopedResource() }
            let folders = try FileManager.default.contentsOfDirectory(at: root, includingPropertiesForKeys: [.isDirectoryKey], options: [.skipsHiddenFiles])
            var found: [SavedRecord] = []
            for folder in folders where (try? folder.resourceValues(forKeys: [.isDirectoryKey]).isDirectory) == true {
                let files = (try? FileManager.default.contentsOfDirectory(at: folder, includingPropertiesForKeys: nil)) ?? []
                guard let json = files.first(where: { $0.pathExtension.lowercased() == "json" && !$0.lastPathComponent.hasSuffix(".dialogue.json") }),
                      let audio = files.first(where: { ["mp3", "m4a", "wav", "aac", "aiff"].contains($0.pathExtension.lowercased()) }) else { continue }
                found.append(SavedRecord(id: UUID(uuidString: folder.lastPathComponent) ?? UUID(), title: folder.lastPathComponent, jsonName: json.lastPathComponent, audioName: audio.lastPathComponent, addedAt: (try? folder.resourceValues(forKeys: [.contentModificationDateKey]).contentModificationDate) ?? Date(), cloudFolder: folder.lastPathComponent))
            }
            cloudRecords = found.sorted { $0.addedAt > $1.addedAt }
            cloudConnected = true
        } catch { self.error = "读取 iCloud 文件夹失败：\(error.localizedDescription)"; cloudConnected = false }
    }

    func importFiles(_ urls: [URL]) {
        error = nil
        for url in urls {
            guard url.startAccessingSecurityScopedResource() else { continue }
            securityURLs.append(url)
            do {
                if url.pathExtension.lowercased() == "json" {
                    let data = try Data(contentsOf: url)
                    let value = try JSONDecoder().decode(Transcript.self, from: data)
                    importedJSON = (value, url.lastPathComponent, data)
                    transcript = value
                    title = url.deletingPathExtension().lastPathComponent
                } else if ["mp3", "m4a", "wav", "aac", "aiff"].contains(url.pathExtension.lowercased()) {
                    let localURL = recordsDirectory().appendingPathComponent(UUID().uuidString).appendingPathExtension(url.pathExtension)
                    try FileManager.default.copyItem(at: url, to: localURL)
                    try AVAudioSession.sharedInstance().setCategory(.playback, mode: .default)
                    try AVAudioSession.sharedInstance().setActive(true)
                    audio = try AVAudioPlayer(contentsOf: localURL)
                    audio?.enableRate = true
                    audio?.rate = rate
                    audio?.prepareToPlay()
                    progressTimer?.invalidate()
                    progressTimer = Timer.scheduledTimer(withTimeInterval: 0.15, repeats: true) { [weak self] _ in
                        Task { @MainActor in self?.refreshPlaybackPosition() }
                    }
                    title = url.deletingPathExtension().lastPathComponent
                    importedAudio = (localURL, url.lastPathComponent)
                }
                saveImportedPairIfReady()
            } catch { self.error = "无法读取文件：\(error.localizedDescription)" }
        }
    }

    func open(_ record: SavedRecord) {
        do {
            let folder = recordsDirectory()
            var jsonURL = folder.appendingPathComponent(record.jsonName)
            var audioURL = folder.appendingPathComponent(record.audioName)
            if let cloudFolder = record.cloudFolder, let data = UserDefaults.standard.data(forKey: "icloudFolderBookmark") {
                var stale = false
                let root = try URL(resolvingBookmarkData: data, options: .withoutUI, relativeTo: nil, bookmarkDataIsStale: &stale)
                guard root.startAccessingSecurityScopedResource() else { throw CocoaError(.fileReadNoPermission) }
                defer { root.stopAccessingSecurityScopedResource() }
                let remote = root.appendingPathComponent(cloudFolder, isDirectory: true)
                let remoteJSON = remote.appendingPathComponent(record.jsonName)
                let remoteAudio = remote.appendingPathComponent(record.audioName)
                jsonURL = folder.appendingPathComponent("\(record.id.uuidString).json")
                audioURL = folder.appendingPathComponent("\(record.id.uuidString).\(record.audioName.split(separator: ".").last ?? "mp3")")
                try Data(contentsOf: remoteJSON).write(to: jsonURL, options: .atomic)
                try FileManager.default.copyItem(at: remoteAudio, to: audioURL)
            }
            transcript = try JSONDecoder().decode(Transcript.self, from: Data(contentsOf: jsonURL))
            try AVAudioSession.sharedInstance().setCategory(.playback, mode: .default)
            try AVAudioSession.sharedInstance().setActive(true)
            audio = try AVAudioPlayer(contentsOf: audioURL)
            audio?.enableRate = true
            audio?.rate = rate
            audio?.prepareToPlay()
            title = record.title
            currentSegment = nil
            progressTimer?.invalidate()
            progressTimer = Timer.scheduledTimer(withTimeInterval: 0.15, repeats: true) { [weak self] _ in
                Task { @MainActor in self?.refreshPlaybackPosition() }
            }
        } catch { self.error = "无法打开记录：\(error.localizedDescription)" }
    }

    private func recordsDirectory() -> URL {
        let url = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask)[0].appendingPathComponent("Records", isDirectory: true)
        try? FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
        return url
    }

    private func loadRecords() {
        let url = recordsDirectory().appendingPathComponent("records.json")
        if let data = try? Data(contentsOf: url), let saved = try? JSONDecoder().decode([SavedRecord].self, from: data) { records = saved }
    }

    private func saveImportedPairIfReady() {
        guard let (_, jsonSourceName, jsonData) = importedJSON, let (audioURL, _) = importedAudio else { return }
        do {
            let id = UUID()
            let jsonName = "\(id.uuidString).json"
            let audioName = audioURL.lastPathComponent
            let jsonURL = recordsDirectory().appendingPathComponent(jsonName)
            try jsonData.write(to: jsonURL, options: .atomic)
            let record = SavedRecord(id: id, title: URL(fileURLWithPath: jsonSourceName).deletingPathExtension().lastPathComponent, jsonName: jsonName, audioName: audioName, addedAt: Date())
            records.insert(record, at: 0)
            try JSONEncoder().encode(records).write(to: recordsDirectory().appendingPathComponent("records.json"), options: .atomic)
            importedJSON = nil
            importedAudio = nil
        } catch { self.error = "保存记录失败：\(error.localizedDescription)" }
    }

    func play(_ segment: Transcript.Segment) {
        guard let audio else { error = "请先导入对应的音频文件"; return }
        if currentSegment == segment.id && audio.isPlaying { audio.pause(); playing = false; repeatingSegment = nil; return }
        audio.currentTime = segment.start
        audio.enableRate = true
        audio.rate = rate
        repeatingSegment = repeatEnabled ? segment : nil
        repeatPlays = repeatEnabled ? 1 : 0
        guard audio.play() else { error = "音频无法启动，请重新导入音频文件"; playing = false; return }
        currentSegment = segment.id
        playing = true
    }

    func togglePlayback() {
        guard let audio else { error = "请先导入音频文件"; return }
        if audio.isPlaying { audio.pause(); playing = false }
        else {
            do { try AVAudioSession.sharedInstance().setActive(true) }
            catch { self.error = "无法启用 iPhone 音频：\(error.localizedDescription)"; return }
            playing = audio.play()
            if !playing { error = "音频无法启动，请重新导入音频文件" }
        }
    }

    func setPlaybackRate(_ newRate: Float) {
        if let audio {
            audio.enableRate = true
            audio.rate = newRate
        }
    }

    private func refreshPlaybackPosition() {
        guard let audio, let segments = transcript?.segments else { return }
        playing = audio.isPlaying
        guard audio.isPlaying else { return }
        let time = audio.currentTime
        if let segment = repeatingSegment, time >= segment.end {
            if repeatLimit == nil || repeatPlays < repeatLimit! {
                repeatPlays += 1
                audio.currentTime = segment.start
                audio.rate = rate
                _ = audio.play()
                return
            }
            repeatingSegment = nil
        }
        let active = segments.last(where: { $0.start <= time && time < $0.end })
            ?? segments.last(where: { $0.start <= time })
        if currentSegment != active?.id { currentSegment = active?.id }
    }
}

struct ReaderView: View {
    @StateObject private var model = ReaderModel()
    @State private var showImporter = false
    @State private var showFolderImporter = false
    @State private var selectedRecord: SavedRecord?
    var body: some View {
        NavigationStack {
            List {
                if let error = model.error { Text(error).foregroundStyle(.red).font(.footnote) }
                if model.cloudRecords.isEmpty {
                    Section {
                        ContentUnavailableView("尚无 iCloud 记录", systemImage: "icloud", description: Text("连接 iCloud Drive/声迹 文件夹，或先在电脑端完成一条新转写。"))
                    }
                } else {
                    Section("iCloud 记录") {
                        ForEach(model.cloudRecords) { record in recordRow(record, cloud: true) }
                    }
                }
                if !model.records.isEmpty {
                    Section("手机已导入") {
                        ForEach(model.records) { record in recordRow(record, cloud: false) }
                    }
                }
            }
            .listStyle(.insetGrouped)
            .navigationTitle("转写记录")
            .toolbar {
                ToolbarItemGroup(placement: .topBarTrailing) {
                    Button { model.refreshCloudRecords() } label: { Image(systemName: "arrow.clockwise") }.accessibilityLabel("刷新记录")
                    Button { showFolderImporter = true } label: { Image(systemName: "icloud") }.accessibilityLabel("连接 iCloud 文件夹")
                    Button { showImporter = true } label: { Image(systemName: "plus") }.accessibilityLabel("导入转写文件")
                }
            }
            .navigationDestination(item: $selectedRecord) { record in
                TranscriptReaderPage(model: model)
                    .onAppear { model.open(record) }
            }
            .fileImporter(isPresented: $showImporter, allowedContentTypes: [.json, .audio, .mp3], allowsMultipleSelection: true) { result in
                switch result { case .success(let urls): model.importFiles(urls); case .failure(let e): model.error = e.localizedDescription }
            }
            .fileImporter(isPresented: $showFolderImporter, allowedContentTypes: [.folder], allowsMultipleSelection: false) { result in
                switch result { case .success(let urls): if let url = urls.first { model.connectCloudFolder(url) }; case .failure(let e): model.error = e.localizedDescription }
            }
        }
    }

    private func recordRow(_ record: SavedRecord, cloud: Bool) -> some View {
        Button { selectedRecord = record } label: {
            HStack(alignment: .top, spacing: 12) {
                Image(systemName: cloud ? "icloud.and.arrow.down" : "waveform")
                    .foregroundStyle(.blue)
                    .frame(width: 24)
                VStack(alignment: .leading, spacing: 5) {
                    Text(record.title)
                        .font(.body.weight(.medium))
                        .foregroundStyle(.primary)
                        .multilineTextAlignment(.leading)
                        .lineLimit(3)
                        .fixedSize(horizontal: false, vertical: true)
                    Text(record.addedAt.formatted(date: .abbreviated, time: .shortened))
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                Spacer(minLength: 0)
                Image(systemName: "chevron.right").font(.caption.weight(.semibold)).foregroundStyle(.tertiary)
            }.padding(.vertical, 5)
        }
        .buttonStyle(.plain)
    }
}

private struct TranscriptReaderPage: View {
    @ObservedObject var model: ReaderModel
    var body: some View {
        VStack(spacing: 10) {
            HStack {
                Text(model.title).font(.headline).lineLimit(2).frame(maxWidth: .infinity, alignment: .leading)
                Button { model.togglePlayback() } label: { Image(systemName: model.playing ? "pause.fill" : "play.fill") }.buttonStyle(.borderedProminent)
                Menu {
                    ForEach([0.5, 0.75, 1.0, 1.25, 1.5, 2.0], id: \.self) { v in Button("\(v, specifier: "%g")×") { model.rate = Float(v); model.setPlaybackRate(Float(v)) } }
                } label: { Text("\(model.rate, specifier: "%g")×") }
                Menu {
                    Toggle("单句循环", isOn: $model.repeatEnabled)
                    Divider()
                    ForEach([1, 2, 3, 5], id: \.self) { count in Button("播放 \(count) 遍") { model.repeatLimit = count } }
                    Button("无限循环") { model.repeatLimit = nil }
                } label: { Image(systemName: model.repeatEnabled ? "repeat.1" : "repeat") }
            }.padding(.horizontal).padding(.top, 8)
            if let transcript = model.transcript {
                ScrollViewReader { proxy in
                    ScrollView {
                        LazyVStack(spacing: 6) {
                            ForEach(transcript.segments) { segment in
                                Button { model.play(segment) } label: {
                                    VStack(alignment: .leading, spacing: 6) {
                                        Text(segment.text).foregroundStyle(.primary).multilineTextAlignment(.leading)
                                        Text(clock(segment.start)).font(.caption.monospacedDigit()).foregroundStyle(.secondary)
                                    }
                                    .frame(maxWidth: .infinity, alignment: .leading)
                                    .padding(12)
                                    .background(model.currentSegment == segment.id ? Color.blue.opacity(0.14) : Color.clear)
                                    .clipShape(RoundedRectangle(cornerRadius: 10))
                                }.buttonStyle(.plain).id(segment.id)
                            }
                        }.padding(.horizontal, 12)
                    }
                    .onChange(of: model.currentSegment) { _, id in
                        guard let id else { return }
                        withAnimation(.easeInOut(duration: 0.2)) { proxy.scrollTo(id, anchor: .center) }
                    }
                }
            }
        }
        .navigationTitle("听读")
        .navigationBarTitleDisplayMode(.inline)
    }
    private func clock(_ seconds: Double) -> String {
        let s = max(0, Int(seconds)); return String(format: "%02d:%02d", s / 60, s % 60)
    }
}
