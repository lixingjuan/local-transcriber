import Foundation
import ZIPFoundation

@main
struct EbookImportCheck {
    static func main() throws {
        let file = FileManager.default.temporaryDirectory
            .appendingPathComponent(UUID().uuidString).appendingPathExtension("epub")
        defer { try? FileManager.default.removeItem(at: file) }

        let archive = try Archive(url: file, accessMode: .create, pathEncoding: nil)
        let entries = [
            ("mimetype", "application/epub+zip"),
            ("META-INF/container.xml", """
            <container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
              <rootfiles><rootfile full-path="OPS/book.opf"/></rootfiles>
            </container>
            """),
            ("OPS/book.opf", """
            <package xmlns="http://www.idpf.org/2007/opf" version="3.0">
              <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
                <dc:title>A &amp; B</dc:title><dc:creator>Author</dc:creator><dc:language>en</dc:language>
              </metadata>
              <manifest>
                <item id="second" href="second.xhtml" media-type="application/xhtml+xml"/>
                <item id="first" href="../Text/chapter%201.xhtml#start" media-type="application/xhtml+xml"/>
                <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>
              </manifest>
              <spine><itemref idref="first"/><itemref idref="nav"/><itemref idref="second"/></spine>
            </package>
            """),
            ("Text/chapter 1.xhtml", """
            <html xmlns="http://www.w3.org/1999/xhtml">
              <head><title>Not the chapter title</title></head>
              <body id="start"><h1>First</h1><p>Hello, <em>world</em>. How are you?</p>
                <script>Ignore this.</script><p hidden="">Ignore this too.</p>
                <p>中文第一句。中文第二句！</p>
              </body>
            </html>
            """),
            ("OPS/second.xhtml", """
            <html xmlns="http://www.w3.org/1999/xhtml"><body><h1>Second</h1><p>Finish here.</p></body></html>
            """),
        ]
        for (path, text) in entries {
            let data = Data(text.utf8)
            try archive.addEntry(with: path, type: .file, uncompressedSize: Int64(data.count),
                                 compressionMethod: path == "mimetype" ? .none : .deflate) { position, size in
                let start = Int(position)
                return data.subdata(in: start..<(start + size))
            }
        }

        let book = try EPUBReader.read(file)
        precondition(book.summary.title == "A & B" && book.summary.author == "Author")
        precondition(book.chapters.map(\.title) == ["First", "Second"])
        let paragraphs = book.chapters[0].paragraphs
        precondition(paragraphs.map { $0.joined() } == ["First", "Hello, world. How are you?", "中文第一句。中文第二句！"])
        precondition(paragraphs[1].count == 2 && paragraphs[2].count == 2)
        let reimport = try EPUBReader.read(file)
        precondition(reimport.summary.id == book.summary.id)
        print("EPUB import checks passed.")

        let markdown = try AttributedString(markdown: """
        # 朗读标题

        - Read **the explanation** and [the guide](https://example.org/guide).

        ~~~swift
        print("Skip this code")
        ~~~
        """)
        let runs = markdown.runs.compactMap { run in
            MarkdownSpeech.text(from: AttributedString(markdown[run.range]),
                                intents: run.presentationIntent?.components.map(\.kind) ?? [])
        }
        let narration = runs.joined(separator: " ")
        precondition(narration.contains("朗读标题") && narration.contains("the explanation") && narration.contains("the guide"))
        precondition(!narration.contains("Skip this code") && !narration.contains("https://"))
        precondition(MarkdownSpeech.text(from: AttributedString("https://example.org"), intents: []) == nil)
        print("Markdown speech checks passed.")
    }
}
