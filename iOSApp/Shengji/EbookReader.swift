import AVFoundation
import MediaPlayer
import NaturalLanguage
import SwiftUI
import Translation

struct EbookPosition: Codable, Equatable {
    var chapter = 0
    var paragraph = 0
    var sentence = 0
}

@MainActor final class EbookNarrator: NSObject, ObservableObject, AVSpeechSynthesizerDelegate {
    static let rates: [Float] = [0.75, 1, 1.25, 1.5, 1.75, 2]
    @Published private(set) var position = EbookPosition()
    @Published private(set) var playing = false
    @Published private(set) var rate: Float = 1
    @Published private(set) var voiceID = ""
    @Published var error: String?
    let book: Ebook
    private let synthesizer = AVSpeechSynthesizer()
    private var currentUtterance: AVSpeechUtterance?
    private var sentenceOffsets: [Int] = []
    private var firstSentence = 0
    private var nextUtterancePosition: EbookPosition?
    private var remoteTargets: [(MPRemoteCommand, Any)] = []
    private let voiceLanguage: String?
    private var voiceKey: String { "ebook.voice." + (voiceLanguage ?? "default") }
    private var progressKey: String { "ebook.progress." + book.summary.id }

    init(book: Ebook) {
        self.book = book
        voiceLanguage = book.language ?? NLLanguageRecognizer.dominantLanguage(
            for: book.chapters[0].paragraphs.prefix(8).flatMap { $0 }.joined(separator: " ")
        )?.rawValue
        super.init()
        synthesizer.delegate = self
        synthesizer.usesApplicationAudioSession = true
        voiceID = UserDefaults.standard.string(forKey: voiceKey) ?? ""
        let savedRate = UserDefaults.standard.float(forKey: "ebook.rate")
        if Self.rates.contains(savedRate) { rate = savedRate }
        if let data = UserDefaults.standard.data(forKey: progressKey),
           let saved = try? JSONDecoder().decode(EbookPosition.self, from: data),
           book.chapters.indices.contains(saved.chapter),
           book.chapters[saved.chapter].paragraphs.indices.contains(saved.paragraph),
           book.chapters[saved.chapter].paragraphs[saved.paragraph].indices.contains(saved.sentence) {
            position = saved
        }
    }

    var hasPrevious: Bool { position != EbookPosition() }
    var hasNext: Bool { next(after: position) != nil }
    var canTranslateBook: Bool {
        let language = voiceLanguage?.lowercased().split(whereSeparator: { $0 == "-" || $0 == "_" }).first
        return language == "en" || language == "eng"
    }
    var voices: [AVSpeechSynthesisVoice] {
        let language = (voiceLanguage ?? Locale.current.identifier).split { $0 == "-" || $0 == "_" }.first
        return AVSpeechSynthesisVoice.speechVoices().filter { $0.language.split(separator: "-").first == language }
            .sorted { lhs, rhs in
                if lhs.quality != rhs.quality { return lhs.quality.rawValue > rhs.quality.rawValue }
                return lhs.name.localizedStandardCompare(rhs.name) == .orderedAscending
            }
    }

    func toggle() { playing ? pause() : play() }

    func play() {
        guard !playing, !book.chapters[position.chapter].paragraphs.isEmpty else { return }
        do {
            let session = AVAudioSession.sharedInstance()
            try session.setCategory(.playback, mode: .spokenAudio)
            try session.setActive(true)
        } catch {
            self.error = "无法开始朗读：\(error.localizedDescription)"
            return
        }
        registerRemoteCommands()
        playing = true
        if currentUtterance == nil || !synthesizer.continueSpeaking() { speakFromPosition() }
        updateNowPlaying()
    }

    func pause() {
        guard playing else { return }
        playing = false
        if !synthesizer.pauseSpeaking(at: .immediate) { cancelUtterance() }
        saveProgress()
        updateNowPlaying()
    }

    func move(to target: EbookPosition, autoplay: Bool? = nil) {
        let shouldPlay = autoplay ?? playing
        cancelUtterance()
        playing = false
        position = target
        saveProgress()
        if shouldPlay { play() }
        else { updateNowPlaying() }
    }

    func selectChapter(_ chapter: Int) { move(to: .init(chapter: chapter)) }

    func selectParagraph(_ paragraph: Int) {
        move(to: .init(chapter: position.chapter, paragraph: paragraph), autoplay: true)
    }

    func stepForward() {
        if let target = next(after: position) { move(to: target) }
    }

    func stepBack() {
        if position.sentence > 0 {
            var target = position
            target.sentence -= 1
            move(to: target)
        } else if position.paragraph > 0 {
            move(to: lastSentence(chapter: position.chapter, paragraph: position.paragraph - 1))
        } else if position.chapter > 0 {
            let chapter = position.chapter - 1
            move(to: lastSentence(chapter: chapter, paragraph: book.chapters[chapter].paragraphs.count - 1))
        }
    }

    func setRate(_ value: Float) {
        guard value != rate else { return }
        rate = value
        UserDefaults.standard.set(value, forKey: "ebook.rate")
        // An already queued utterance has a fixed rate. Restart at the current sentence.
        move(to: position)
    }

    func setVoice(_ identifier: String) {
        guard identifier != voiceID else { return }
        voiceID = identifier
        UserDefaults.standard.set(identifier, forKey: voiceKey)
        move(to: position)
    }

    func close() {
        saveProgress()
        playing = false
        cancelUtterance()
        if !remoteTargets.isEmpty {
            for (command, target) in remoteTargets { command.removeTarget(target) }
            remoteTargets.removeAll()
            MPNowPlayingInfoCenter.default().nowPlayingInfo = nil
        }
    }

    func saveProgress() {
        if let data = try? JSONEncoder().encode(position) { UserDefaults.standard.set(data, forKey: progressKey) }
    }

    private func lastSentence(chapter: Int, paragraph: Int) -> EbookPosition {
        .init(chapter: chapter, paragraph: paragraph,
              sentence: book.chapters[chapter].paragraphs[paragraph].count - 1)
    }

    private func next(after value: EbookPosition) -> EbookPosition? {
        let paragraphs = book.chapters[value.chapter].paragraphs
        if value.sentence + 1 < paragraphs[value.paragraph].count {
            return .init(chapter: value.chapter, paragraph: value.paragraph, sentence: value.sentence + 1)
        }
        if value.paragraph + 1 < paragraphs.count {
            return .init(chapter: value.chapter, paragraph: value.paragraph + 1)
        }
        return value.chapter + 1 < book.chapters.count ? .init(chapter: value.chapter + 1) : nil
    }

    private func speakFromPosition() {
        let sentences = book.chapters[position.chapter].paragraphs[position.paragraph]
        var speech = ""
        sentenceOffsets = []
        firstSentence = position.sentence
        for sentence in sentences.dropFirst(firstSentence) {
            if speech.utf16.count >= 1_200 { break }
            sentenceOffsets.append(speech.utf16.count)
            speech += sentence
        }
        let end = EbookPosition(chapter: position.chapter, paragraph: position.paragraph,
                                sentence: firstSentence + sentenceOffsets.count - 1)
        nextUtterancePosition = next(after: end)
        let utterance = AVSpeechUtterance(string: speech)
        utterance.voice = selectedVoice()
        utterance.rate = min(AVSpeechUtteranceMaximumSpeechRate,
                             max(AVSpeechUtteranceMinimumSpeechRate, AVSpeechUtteranceDefaultSpeechRate * rate))
        currentUtterance = utterance
        synthesizer.speak(utterance)
    }

    private func selectedVoice() -> AVSpeechSynthesisVoice? {
        if !voiceID.isEmpty, let voice = AVSpeechSynthesisVoice(identifier: voiceID) { return voice }
        guard let language = voiceLanguage?.replacingOccurrences(of: "_", with: "-") else { return nil }
        if let voice = AVSpeechSynthesisVoice(language: language) { return voice }
        if language.lowercased() == "zh-hant" {
            return AVSpeechSynthesisVoice(language: "zh-TW") ?? voices.first
        }
        if language.lowercased().hasPrefix("zh") {
            return AVSpeechSynthesisVoice(language: "zh-CN") ?? voices.first
        }
        return voices.first
    }

    private func cancelUtterance() {
        currentUtterance = nil
        synthesizer.stopSpeaking(at: .immediate)
    }

    nonisolated func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer, willSpeakRangeOfSpeechString range: NSRange,
                                       utterance: AVSpeechUtterance) {
        let id = ObjectIdentifier(utterance)
        Task { @MainActor [weak self] in
            guard let self, playing, currentUtterance.map(ObjectIdentifier.init) == id,
                  let offset = sentenceOffsets.lastIndex(where: { $0 <= range.location }) else { return }
            let sentence = firstSentence + offset
            if sentence > position.sentence {
                position.sentence = sentence
                saveProgress()
            }
        }
    }

    nonisolated func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer, didFinish utterance: AVSpeechUtterance) {
        let id = ObjectIdentifier(utterance)
        Task { @MainActor [weak self] in
            guard let self, currentUtterance.map(ObjectIdentifier.init) == id else { return }
            currentUtterance = nil
            if let nextUtterancePosition {
                position = nextUtterancePosition
                if playing { speakFromPosition() }
            } else {
                position = lastSentence(chapter: position.chapter, paragraph: position.paragraph)
                playing = false
            }
            saveProgress()
            updateNowPlaying()
        }
    }

    private func registerRemoteCommands() {
        guard remoteTargets.isEmpty else { return }
        let center = MPRemoteCommandCenter.shared()
        let commands: [(MPRemoteCommand, @MainActor (EbookNarrator) -> Void)] = [
            (center.playCommand, { $0.play() }),
            (center.pauseCommand, { $0.pause() }),
            (center.togglePlayPauseCommand, { $0.toggle() }),
        ]
        for (command, action) in commands {
            let target = command.addTarget { [weak self] _ in
                guard let self else { return .noActionableNowPlayingItem }
                Task { @MainActor in
                    guard !self.remoteTargets.isEmpty else { return }
                    action(self)
                }
                return .success
            }
            remoteTargets.append((command, target))
        }
    }

    private func updateNowPlaying() {
        guard !remoteTargets.isEmpty else { return }
        MPNowPlayingInfoCenter.default().nowPlayingInfo = [
            MPMediaItemPropertyTitle: book.summary.title,
            MPMediaItemPropertyAlbumTitle: book.chapters[position.chapter].title,
            MPMediaItemPropertyArtist: book.summary.author,
            MPNowPlayingInfoPropertyMediaType: MPNowPlayingInfoMediaType.audio.rawValue,
            MPNowPlayingInfoPropertyPlaybackRate: playing ? Double(rate) : 0,
        ]
    }
}

struct EbookReadingView: View {
    @Environment(\.scenePhase) private var scenePhase
    @StateObject private var narrator: EbookNarrator
    @State private var showChapters = false
    init(book: Ebook) {
        _narrator = StateObject(wrappedValue: EbookNarrator(book: book))
    }

    var body: some View {
        chapterReader
        .toolbar {
            ToolbarItem(placement: .secondaryAction) {
                Menu("朗读声音", systemImage: "waveform") {
                    Picker("朗读声音", selection: Binding(get: { narrator.voiceID }, set: narrator.setVoice)) {
                        Text("系统默认").tag("")
                        ForEach(narrator.voices, id: \.identifier) { voice in
                            Text(voiceLabel(voice)).tag(voice.identifier)
                        }
                    }
                }
            }
        }
        .safeAreaInset(edge: .bottom, spacing: 0) { playbackBar }
        .sheet(isPresented: $showChapters) {
            NavigationStack {
                List(narrator.book.chapters.indices, id: \.self) { index in
                    Button {
                        narrator.selectChapter(index)
                        showChapters = false
                    } label: {
                        HStack {
                            Text(narrator.book.chapters[index].title)
                            Spacer()
                            if index == narrator.position.chapter { Image(systemName: "checkmark") }
                        }
                    }
                }
                .navigationTitle("目录")
                .navigationBarTitleDisplayMode(.inline)
                .toolbar { ToolbarItem(placement: .cancellationAction) { Button("关闭") { showChapters = false } } }
            }
        }
        .alert("朗读", isPresented: Binding(get: { narrator.error != nil }, set: { if !$0 { narrator.error = nil } })) {
            Button("确定", role: .cancel) {}
        } message: { Text(narrator.error ?? "") }
        .onChange(of: scenePhase) { _, phase in if phase != .active { narrator.saveProgress() } }
        .onReceive(NotificationCenter.default.publisher(for: AVAudioSession.interruptionNotification)) { notification in
            if notification.userInfo?[AVAudioSessionInterruptionTypeKey] as? UInt == AVAudioSession.InterruptionType.began.rawValue {
                narrator.pause()
            }
        }
        .onReceive(NotificationCenter.default.publisher(for: AVAudioSession.routeChangeNotification)) { notification in
            if notification.userInfo?[AVAudioSessionRouteChangeReasonKey] as? UInt == AVAudioSession.RouteChangeReason.oldDeviceUnavailable.rawValue {
                narrator.pause()
            }
        }
        .onDisappear { narrator.close() }
    }

    @ViewBuilder private var chapterReader: some View {
        let index = narrator.position.chapter
        let chapter = narrator.book.chapters[index]
        if #available(iOS 18.0, *), narrator.canTranslateBook {
            EbookChapterTranslation(bookID: narrator.book.summary.id, chapterIndex: index, chapter: chapter) { translations in
                chapterText(chapter, translations: translations)
            }
            .id(index)
        } else {
            chapterText(chapter, translations: [:]).id(index)
        }
    }

    private func chapterText(_ chapter: Ebook.Chapter, translations: [Int: String]) -> some View {
        let startsWithHeading = chapter.paragraphs.first?.joined() == chapter.title
        let top = startsWithHeading ? 0 : -1
        return ScrollViewReader { proxy in
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 17) {
                    if !startsWithHeading {
                        Text(chapter.title).font(.title2.bold()).accessibilityAddTraits(.isHeader).id(-1)
                    }
                    ForEach(chapter.paragraphs.indices, id: \.self) { index in
                        let isHeading = index == 0 && startsWithHeading
                        VStack(alignment: .leading, spacing: 6) {
                            Text(displayText(chapter.paragraphs[index], paragraph: index))
                                .font(isHeading ? .title2.bold() : .body)
                                .accessibilityAddTraits(isHeading ? .isHeader : [])
                                .lineSpacing(5)
                                .contextMenu {
                                    Button("从本段朗读", systemImage: "play.fill") { narrator.selectParagraph(index) }
                                }
                                .accessibilityAction(named: Text("从本段朗读")) { narrator.selectParagraph(index) }
                            if let translation = translations[index] {
                                Text(translation)
                                    .font(.subheadline)
                                    .foregroundStyle(.secondary)
                                    .lineSpacing(4)
                            }
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .id(index)
                    }
                }
                .frame(maxWidth: 720)
                .padding(20)
                .frame(maxWidth: .infinity)
            }
            .onChange(of: narrator.position.paragraph, initial: true) { _, paragraph in
                proxy.scrollTo(paragraph == 0 && !narrator.playing ? top : paragraph, anchor: .center)
            }
            .onChange(of: narrator.playing) { _, playing in
                if playing { proxy.scrollTo(narrator.position.paragraph, anchor: .center) }
            }
        }
    }

    private func displayText(_ sentences: [String], paragraph: Int) -> AttributedString {
        guard paragraph == narrator.position.paragraph else {
            return AttributedString(sentences.joined())
        }
        var text = AttributedString()
        for (index, sentence) in sentences.enumerated() {
            var part = AttributedString(sentence)
            if index == narrator.position.sentence {
                part.backgroundColor = Color.accentColor.opacity(0.18)
            }
            text += part
        }
        return text
    }

    private func voiceLabel(_ voice: AVSpeechSynthesisVoice) -> String {
        let locale = Locale.current.localizedString(forIdentifier: voice.language) ?? voice.language
        switch voice.quality {
        case .enhanced: return "\(voice.name) · \(locale) · 增强"
        case .premium: return "\(voice.name) · \(locale) · 高级"
        default: return "\(voice.name) · \(locale)"
        }
    }

    private var playbackBar: some View {
        HStack {
            Button {
                showChapters = true
            } label: {
                Label("目录", systemImage: "list.bullet")
                    .labelStyle(.titleAndIcon)
                    .font(.subheadline)
                    .frame(minWidth: 44, minHeight: 44)
            }
            Spacer(minLength: 8)
            Button("上一句", systemImage: "backward.end.fill", action: narrator.stepBack)
                .disabled(!narrator.hasPrevious)
            Spacer()
            Button(narrator.playing ? "暂停" : "朗读", systemImage: narrator.playing ? "pause.fill" : "play.fill",
                   action: narrator.toggle)
                .font(.title2)
                .buttonStyle(.borderedProminent)
                .buttonBorderShape(.circle)
            Spacer()
            Button("下一句", systemImage: "forward.end.fill", action: narrator.stepForward)
                .disabled(!narrator.hasNext)
            Spacer()
            Menu {
                Picker("朗读语速", selection: Binding(get: { narrator.rate }, set: narrator.setRate)) {
                    ForEach(EbookNarrator.rates, id: \.self) { rate in
                        Text("\(rate.formatted())×").tag(rate)
                    }
                }
            } label: {
                Text("\(narrator.rate.formatted())×")
                    .monospacedDigit()
                    .frame(minWidth: 44, minHeight: 44)
            }
            .accessibilityLabel("朗读语速")
            .accessibilityValue("\(narrator.rate.formatted()) 倍")
        }
        .labelStyle(.iconOnly)
        .buttonStyle(.borderless)
        .padding(.horizontal, 24)
        .padding(.vertical, 6)
        .background(.bar)
    }
}

@available(iOS 18.0, *)
private struct EbookChapterTranslation<Content: View>: View {
    let bookID: String
    let chapterIndex: Int
    let chapter: Ebook.Chapter
    @ViewBuilder let content: ([Int: String]) -> Content
    @State private var translations: [Int: String] = [:]
    @State private var configuration: TranslationSession.Configuration?
    @State private var loaded = false
    @State private var visible = true
    @State private var errorMessage: String?

    private var paragraphCount: Int { chapter.paragraphs.count }

    var body: some View {
        VStack(spacing: 0) {
            if loaded {
                HStack {
                    if configuration != nil {
                        ProgressView(value: Double(translations.count), total: Double(paragraphCount)) {
                            Text("正在翻译 \(translations.count)/\(paragraphCount) 段")
                        }
                    } else {
                        if translations.count < paragraphCount {
                            Button("翻译本章", systemImage: "translate") {
                                visible = true
                                configuration = .init(source: Locale.Language(identifier: "en"),
                                                      target: Locale.Language(identifier: "zh-Hans"))
                            }
                            .buttonStyle(.bordered)
                        }
                        if !translations.isEmpty {
                            Button(visible ? "隐藏译文" : "显示译文") { visible.toggle() }
                        }
                        Spacer(minLength: 0)
                    }
                }
                .font(.subheadline)
                .padding(.horizontal, 20)
                .padding(.vertical, 8)
                .background(.bar)
            }
            content(visible ? translations : [:])
        }
        .task {
            do {
                translations = try await EbookTranslationCache.shared.load(
                    bookID: bookID, chapter: chapterIndex, paragraphCount: paragraphCount
                )
            } catch {
                errorMessage = error.localizedDescription
            }
            loaded = true
        }
        .translationTask(configuration) { session in
            await translate(using: session)
        }
        .alert("翻译未完成", isPresented: Binding(
            get: { errorMessage != nil }, set: { if !$0 { errorMessage = nil } }
        )) {
            Button("确定", role: .cancel) {}
        } message: {
            Text(errorMessage ?? "")
        }
    }

    @MainActor
    private func translate(using session: TranslationSession) async {
        defer { configuration = nil }
        let pending = chapter.paragraphs.indices.filter { translations[$0] == nil }
        let batchSize = 16
        do {
            for offset in stride(from: 0, to: pending.count, by: batchSize) {
                try Task.checkCancellation()
                let batch = pending.dropFirst(offset).prefix(batchSize)
                let requests = batch.map { index in
                    TranslationSession.Request(sourceText: chapter.paragraphs[index].joined(),
                                               clientIdentifier: String(index))
                }
                let responses = try await session.translations(from: requests)
                try Task.checkCancellation()
                var translated: [Int: String] = [:]
                for response in responses {
                    guard let index = response.clientIdentifier.flatMap(Int.init), batch.contains(index) else { continue }
                    let text = response.targetText.trimmingCharacters(in: .whitespacesAndNewlines)
                    if !text.isEmpty { translated[index] = text }
                }
                if !translated.isEmpty {
                    translations = try await EbookTranslationCache.shared.save(
                        translated, bookID: bookID, chapter: chapterIndex, paragraphCount: paragraphCount
                    )
                }
            }
            if translations.count < paragraphCount {
                errorMessage = "部分段落没有译文，可以再次点击「翻译本章」补译。"
            }
        } catch {
            if !Task.isCancelled, !(error is CancellationError) {
                errorMessage = error.localizedDescription
            }
        }
    }
}
