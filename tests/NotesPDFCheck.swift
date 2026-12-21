import Foundation
import PDFKit

@main
struct NotesPDFCheck {
    static func main() throws {
        let url = URL(fileURLWithPath: CommandLine.arguments[1])
        let book = try NotesPDF(copying: url, sourceURL: url)
        guard let document = PDFDocument(url: book.snapshot),
              let page = document.page(at: 0), let text = page.string else {
            preconditionFailure("Cannot read text from the PDF fixture")
        }
        let source = "哈希表发生冲突时，可以使用 separate chaining。"
        let range = (text as NSString).range(of: source)
        precondition(range.location != NSNotFound && page.selection(for: range)?.string == source)
        print("PDF selection checks passed.")
        if CommandLine.arguments.count > 2 {
            let outlineURL = URL(fileURLWithPath: CommandLine.arguments[2])
            guard let outlined = PDFDocument(url: outlineURL) else { preconditionFailure("Cannot open outline fixture") }
            let entries = NotesPDFOutlineEntry.entries(in: outlined)
            precondition(NotesPDFOutlineEntry.entries(in: document).isEmpty)
            precondition(entries.map(\.title) == ["Data structures", "Hash tables"])
            precondition(entries.map(\.depth) == [0, 1])
            precondition(entries.map(\.pageNumber) == [1, 2])
            print("PDF outline checks passed.")
        }
    }
}
