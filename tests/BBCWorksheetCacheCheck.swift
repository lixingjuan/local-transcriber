import AppKit
import Foundation
import PDFKit

private final class WorksheetResponse: URLProtocol {
    static var body = Data()
    static var requestCount = 0

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        Self.requestCount += 1
        let response = HTTPURLResponse(
            url: request.url!, statusCode: 200, httpVersion: nil,
            headerFields: ["Content-Type": "application/pdf"]
        )!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: Self.body)
        client?.urlProtocolDidFinishLoading(self)
    }

    override func stopLoading() {}
}

@main
struct BBCWorksheetCacheCheck {
    static func main() async throws {
        let image = NSImage(size: NSSize(width: 420, height: 590), flipped: false) { rect in
            NSColor.white.setFill()
            rect.fill()
            let headings: [(String, CGFloat, CGFloat)] = [
                ("BBC worksheet preview test", 22, 520),
                ("1. Listen to a sentence. What did you hear?", 15, 460),
                ("2. Check your answer against the recording.", 15, 405),
            ]
            for (text, size, y) in headings {
                (text as NSString).draw(at: NSPoint(x: 28, y: y), withAttributes: [
                    .font: NSFont.systemFont(ofSize: size),
                    .foregroundColor: NSColor.black,
                ])
            }
            return true
        }
        let sample = PDFDocument()
        sample.insert(PDFPage(image: image)!, at: 0)
        WorksheetResponse.body = sample.dataRepresentation()!

        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: folder) }
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [WorksheetResponse.self]
        let session = URLSession(configuration: configuration)
        let source = URL(string: "http://downloads.bbc.co.uk/worksheet.pdf#page=1")!
        let store = BBCWorksheetStore(directory: folder, session: session)
        let downloaded = try await store.localPDF(for: source)
        let page = PDFDocument(url: downloaded)?.page(at: 0)
        precondition(page != nil && WorksheetResponse.requestCount == 1)

        session.invalidateAndCancel()
        let reopened = BBCWorksheetStore(directory: folder, session: session)
        let offline = try await reopened.localPDF(for: source)
        precondition(offline == downloaded && WorksheetResponse.requestCount == 1)
        if let preview = CommandLine.arguments.dropFirst().first {
            try FileManager.default.copyItem(at: offline, to: URL(fileURLWithPath: preview))
        }

        WorksheetResponse.body = Data("<html>Not a worksheet</html>".utf8)
        let failing = BBCWorksheetStore(directory: folder, session: URLSession(configuration: configuration))
        do {
            _ = try await failing.localPDF(for: URL(string: "https://downloads.bbc.co.uk/broken.pdf")!)
            preconditionFailure("An HTML response was accepted as a worksheet")
        } catch WorksheetError.invalidPDF {
            precondition(try! FileManager.default.contentsOfDirectory(atPath: folder.path).count == 1)
        }
        print("PDF download, offline reopen, and invalid response checks passed.")
    }
}
