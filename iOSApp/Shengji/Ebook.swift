import CryptoKit
import Foundation
import NaturalLanguage
import ZIPFoundation

struct EbookSummary: Codable, Identifiable, Sendable {
    let id: String
    let title: String
    let author: String
}

struct Ebook: Codable, Sendable {
    struct Chapter: Codable, Sendable {
        let title: String
        let paragraphs: [[String]]
    }

    let summary: EbookSummary
    let language: String?
    let chapters: [Chapter]
}

enum MarkdownSpeech {
    static func text(from rendered: AttributedString, intents: [PresentationIntent.Kind]) -> String? {
        guard !intents.contains(where: {
            switch $0 {
            case .codeBlock, .table, .thematicBreak: true
            default: false
            }
        }) else { return nil }
        let text = String(rendered.characters)
            .replacingOccurrences(of: #"(?i)\b(?:https?://|mailto:)[^\s<>()]+"#, with: "", options: .regularExpression)
            .split(whereSeparator: \.isWhitespace).joined(separator: " ")
        return text.isEmpty ? nil : text
    }
}

actor EbookTranslationCache {
    static let shared = EbookTranslationCache()

    func load(bookID: String, chapter: Int, paragraphCount: Int) throws -> [Int: String] {
        let file = try cacheFile(bookID: bookID, chapter: chapter)
        do {
            let data = try Data(contentsOf: file)
            let saved = try JSONDecoder().decode([Int: String].self, from: data)
            return saved.filter { (0..<paragraphCount).contains($0.key) && !$0.value.isEmpty }
        } catch let error as CocoaError where error.code == .fileReadNoSuchFile {
            return [:]
        } catch is DecodingError {
            // A malformed cache can be regenerated from the book.
            return [:]
        }
    }

    func save(_ batch: [Int: String], bookID: String, chapter: Int, paragraphCount: Int) throws -> [Int: String] {
        var saved = try load(bookID: bookID, chapter: chapter, paragraphCount: paragraphCount)
        saved.merge(batch) { _, latest in latest }
        let file = try cacheFile(bookID: bookID, chapter: chapter)
        try FileManager.default.createDirectory(at: file.deletingLastPathComponent(), withIntermediateDirectories: true)
        try JSONEncoder().encode(saved).write(to: file, options: .atomic)
        return saved
    }

    private func cacheFile(bookID: String, chapter: Int) throws -> URL {
        let support = try FileManager.default.url(for: .applicationSupportDirectory, in: .userDomainMask,
                                                  appropriateFor: nil, create: true)
        return support.appendingPathComponent("EbookTranslations", isDirectory: true)
            .appendingPathComponent(bookID, isDirectory: true)
            .appendingPathComponent("\(chapter).en-zh-Hans.json")
    }
}

enum EPUBReader {
    enum Failure: LocalizedError {
        case invalid, unsupported, tooLarge

        var errorDescription: String? {
            switch self {
            case .invalid: "无法读取这本 EPUB，文件可能不完整。"
            case .unsupported: "这本 EPUB 没有可朗读的正文，或正文受保护。"
            case .tooLarge: "这本 EPUB 的正文超过了导入大小限制。"
            }
        }
    }

    static func read(_ file: URL) throws -> Ebook {
        let archive: Archive
        do { archive = try Archive(url: file, accessMode: .read, pathEncoding: nil) }
        catch { throw Failure.invalid }
        var entries: [String: Entry] = [:]
        for (index, entry) in archive.enumerated() {
            guard index < 20_000 else { throw Failure.tooLarge }
            if entry.type == .file, entries[entry.path] == nil { entries[entry.path] = entry }
        }
        var remaining = 48 * 1024 * 1024
        func xml(_ path: String, kind: EPUBXML.Kind) throws -> EPUBXML {
            guard let entry = entries[path] else { throw Failure.invalid }
            let limit = min(remaining, 8 * 1024 * 1024)
            guard entry.uncompressedSize <= UInt64(limit) else { throw Failure.tooLarge }
            var data = Data()
            let checksum = try archive.extract(entry) { chunk in
                guard chunk.count <= limit - data.count else { throw Failure.tooLarge }
                data.append(chunk)
            }
            guard checksum == entry.checksum else { throw Failure.invalid }
            remaining -= data.count
            let result = EPUBXML(kind)
            let parser = XMLParser(data: data)
            parser.shouldProcessNamespaces = true
            parser.externalEntityResolvingPolicy = .never
            parser.delegate = result
            guard parser.parse() else { throw Failure.invalid }
            return result
        }

        let container = try xml("META-INF/container.xml", kind: .container)
        guard let packagePath = container.packagePath else { throw Failure.invalid }
        let package = try xml(packagePath, kind: .package)
        let language = package.metadata["language"]
        let tokenizer = NLTokenizer(unit: .sentence)
        if let language, let primary = language.split(whereSeparator: { $0 == "-" || $0 == "_" }).first {
            let code = String(primary).lowercased()
            tokenizer.setLanguage(code == "zh" ? (language.lowercased().contains("hant") ? .traditionalChinese : .simplifiedChinese)
                                                  : NLLanguage(rawValue: code))
        }

        let title = package.metadata["title"] ?? file.deletingPathExtension().lastPathComponent
        let author = package.metadata["creator"] ?? ""
        var chapters: [Ebook.Chapter] = []
        var digest = SHA256()
        digest.update(data: Data("\(title)\u{0}\(author)\u{0}\(language ?? "")\u{0}".utf8))
        for id in package.spine {
            guard let href = package.documents[id], let path = archivePath(href, from: packagePath) else { continue }
            let document: EPUBXML
            do { document = try xml(path, kind: .chapter) }
            catch Failure.invalid { throw Failure.unsupported }
            guard !document.paragraphs.isEmpty else { continue }
            let chapterTitle = document.heading ?? "第 \(chapters.count + 1) 章"
            var paragraphs: [[String]] = []
            for paragraph in document.paragraphs {
                digest.update(data: Data((paragraph + "\u{0}").utf8))
                tokenizer.string = paragraph
                var sentences: [String] = []
                // Keep spaces between sentences and after inline markup.
                var start = paragraph.startIndex
                tokenizer.enumerateTokens(in: paragraph.startIndex..<paragraph.endIndex) { range, _ in
                    sentences.append(String(paragraph[start..<range.upperBound]))
                    start = range.upperBound
                    return true
                }
                if start < paragraph.endIndex, !sentences.isEmpty {
                    sentences[sentences.count - 1] += paragraph[start...]
                }
                paragraphs.append(sentences.isEmpty ? [paragraph] : sentences)
            }
            digest.update(data: Data("\u{0}\(chapterTitle)\u{0}".utf8))
            chapters.append(.init(title: chapterTitle, paragraphs: paragraphs))
            guard chapters.count <= 2_000 else { throw Failure.tooLarge }
        }
        guard !chapters.isEmpty else { throw Failure.unsupported }
        let id = digest.finalize().map { String(format: "%02x", $0) }.joined()
        return Ebook(summary: .init(id: id, title: title, author: author), language: language, chapters: chapters)
    }

    private static func archivePath(_ href: String, from package: String) -> String? {
        let base = URL(fileURLWithPath: "/").appendingPathComponent(package).deletingLastPathComponent()
        guard let url = URL(string: href, relativeTo: base.appendingPathComponent("", isDirectory: true)),
              url.isFileURL, url.host == nil || url.host == "" else { return nil }
        return String(url.standardizedFileURL.path.dropFirst())
    }
}

private final class EPUBXML: NSObject, XMLParserDelegate {
    enum Kind { case container, package, chapter }

    private static let blocks: Set<String> = ["address", "blockquote", "dd", "div", "dt", "figcaption",
                                               "li", "p", "pre", "section", "td", "th",
                                               "h1", "h2", "h3", "h4", "h5", "h6"]
    private static let headings: Set<String> = ["h1", "h2", "h3", "h4", "h5", "h6"]
    private static let skipped: Set<String> = ["script", "style", "nav", "svg", "rt", "rp"]
    private let kind: Kind
    private var stack: [String] = []
    private var fields: [String] = []
    private var text = ""
    private var bodyDepth: Int?
    private var skipDepth: Int?
    private var headingDepth: Int?
    private(set) var packagePath: String?
    private(set) var metadata: [String: String] = [:]
    private(set) var documents: [String: String] = [:]
    private(set) var spine: [String] = []
    private(set) var heading: String?
    private(set) var paragraphs: [String] = []

    init(_ kind: Kind) { self.kind = kind }

    func parser(_ parser: XMLParser, didStartElement name: String, namespaceURI: String?,
                qualifiedName: String?, attributes: [String: String]) {
        let parent = stack.last
        stack.append(name)
        guard stack.count <= 128 else { parser.abortParsing(); return }
        switch kind {
        case .container:
            if name == "rootfile", packagePath == nil { packagePath = attributes["full-path"] }
        case .package:
            if parent == "metadata", ["title", "creator", "language"].contains(name) {
                fields = stack
                text = ""
            } else if name == "item", parent == "manifest", let id = attributes["id"],
                      let href = attributes["href"], attributes["media-type"] == "application/xhtml+xml",
                      attributes["properties"]?.split(whereSeparator: \.isWhitespace).contains("nav") != true {
                documents[id] = href
            } else if name == "itemref", parent == "spine", attributes["linear"] != "no",
                      let id = attributes["idref"] {
                spine.append(id)
                if spine.count > 2_000 { parser.abortParsing() }
            }
        case .chapter:
            if name == "body" { bodyDepth = stack.count }
            guard bodyDepth != nil, skipDepth == nil else { return }
            if Self.skipped.contains(name) || attributes["hidden"] != nil ||
                attributes["aria-hidden"] == "true" {
                skipDepth = stack.count
            } else if Self.blocks.contains(name) || name == "br" {
                appendParagraph()
                if Self.headings.contains(name), heading == nil { headingDepth = stack.count }
            } else if name == "img", let alt = attributes["alt"], !alt.isEmpty {
                text += " \(alt) "
            }
        }
    }

    func parser(_ parser: XMLParser, foundCharacters string: String) {
        if kind == .package && !fields.isEmpty || kind == .chapter && bodyDepth != nil && skipDepth == nil {
            text += string
        }
    }

    func parser(_ parser: XMLParser, didEndElement name: String, namespaceURI: String?, qualifiedName: String?) {
        defer { _ = stack.popLast() }
        if kind == .package, fields == stack {
            let value = text.split(whereSeparator: \.isWhitespace).joined(separator: " ")
            if !value.isEmpty, metadata[name] == nil { metadata[name] = value }
            fields = []
            text = ""
        }
        guard kind == .chapter, bodyDepth != nil else { return }
        if let skipDepth {
            if skipDepth == stack.count { self.skipDepth = nil }
            return
        }
        if Self.blocks.contains(name) || name == "body" { appendParagraph() }
        if headingDepth == stack.count { headingDepth = nil }
        if bodyDepth == stack.count { bodyDepth = nil }
    }

    private func appendParagraph() {
        let value = text.split(whereSeparator: \.isWhitespace).joined(separator: " ")
        text = ""
        guard !value.isEmpty else { return }
        if headingDepth != nil, heading == nil { heading = value }
        paragraphs.append(value)
    }
}
