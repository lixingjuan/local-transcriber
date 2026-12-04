import AppKit
import Foundation
import NaturalLanguage
import SwiftUI
import Translation

private struct TranslationJob: Decodable {
    struct Segment: Decodable {
        let index: Int
        let text: String
    }

    let sourceLanguage: String?
    let sample: String
    let segments: [Segment]
}

private struct TranslationEvent: Encodable {
    var translations: [String: String]? = nil
    var error: String? = nil
    var done: Bool? = nil

    func send() {
        guard let data = try? JSONEncoder().encode(self) else { return }
        FileHandle.standardOutput.write(data + Data([0x0A]))
    }
}

@main
struct ShengjiTranslationHelper: App {
    private let job: TranslationJob

    init() {
        do {
            let data = FileHandle.standardInput.readDataToEndOfFile()
            job = try JSONDecoder().decode(TranslationJob.self, from: data)
        } catch {
            TranslationEvent(error: "无法读取翻译请求。", done: true).send()
            exit(1)
        }
    }

    var body: some Scene {
        Window("声迹 · 系统翻译", id: "translation") {
            TranslationProgress(job: job)
        }
        .windowResizability(.contentSize)
    }
}

private struct TranslationProgress: View {
    let job: TranslationJob
    @State private var configuration: TranslationSession.Configuration?
    @State private var completed = 0

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("翻译为简体中文").font(.headline)
            ProgressView(value: Double(completed), total: Double(max(1, job.segments.count))) {
                Text(completed == 0 ? "正在准备系统翻译…" : "已翻译 \(completed) / \(job.segments.count) 段")
            }
            HStack {
                Spacer()
                Button("取消") { finish(error: "已取消翻译。") }
                    .keyboardShortcut(.cancelAction)
            }
        }
        .padding(20)
        .frame(width: 340)
        .onAppear {
            let detected = job.sourceLanguage ?? NLLanguageRecognizer.dominantLanguage(for: job.sample)?.rawValue
            if detected == NLLanguage.simplifiedChinese.rawValue {
                finish(error: "这篇逐字稿已经是简体中文。")
                return
            }
            configuration = .init(
                source: detected.map { Locale.Language(identifier: $0) },
                target: Locale.Language(identifier: "zh-Hans")
            )
            NSApp.activate(ignoringOtherApps: true)
        }
        .onDisappear { finish(error: "已取消翻译。") }
        .translationTask(configuration) { session in
            await translate(using: session)
        }
    }

    @MainActor
    private func translate(using session: TranslationSession) async {
        do {
            for offset in stride(from: 0, to: job.segments.count, by: 24) {
                try Task.checkCancellation()
                let batch = job.segments.dropFirst(offset).prefix(24)
                let requests = batch.map {
                    TranslationSession.Request(sourceText: $0.text, clientIdentifier: String($0.index))
                }
                let responses = try await session.translations(from: requests)
                try Task.checkCancellation()
                let ids = Set(batch.map { String($0.index) })
                var translations: [String: String] = [:]
                for response in responses {
                    guard let id = response.clientIdentifier, ids.contains(id) else { continue }
                    let text = response.targetText.trimmingCharacters(in: .whitespacesAndNewlines)
                    if !text.isEmpty { translations[id] = text }
                }
                if !translations.isEmpty {
                    TranslationEvent(translations: translations).send()
                    completed += translations.count
                }
            }
            finish(error: completed < job.segments.count ? "部分段落未返回译文，可以再次点击按钮补译。" : nil)
        } catch is CancellationError {
            finish(error: "已取消翻译。")
        } catch {
            finish(error: error.localizedDescription)
        }
    }

    private func finish(error: String?) {
        TranslationEvent(error: error, done: true).send()
        exit(0)
    }
}
