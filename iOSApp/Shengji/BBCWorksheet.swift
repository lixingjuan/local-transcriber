import CryptoKit
import Foundation
import PDFKit

func bbcResourceURL(_ address: String?) -> URL? {
    guard let address, let url = URL(string: address),
          let scheme = url.scheme?.lowercased(), ["http", "https"].contains(scheme),
          let host = url.host?.lowercased(),
          ["bbc.co.uk", "bbc.com", "bbci.co.uk"].contains(where: {
              host == $0 || host.hasSuffix("." + $0)
          }) else { return nil }
    return url
}

actor BBCWorksheetStore {
    static let shared = BBCWorksheetStore()
    private let directory: URL
    private let session: URLSession

    init(directory: URL? = nil, session: URLSession = .shared) {
        self.directory = directory ?? URL.applicationSupportDirectory
            .appendingPathComponent("BBCWorksheets", isDirectory: true)
        self.session = session
    }

    func localPDF(for source: URL) async throws -> URL {
        guard var requestURL = URLComponents(url: source, resolvingAgainstBaseURL: false),
              bbcResourceURL(source.absoluteString) != nil else {
            throw WorksheetError.invalidPDF
        }
        requestURL.scheme = "https"
        requestURL.fragment = nil
        guard let url = requestURL.url else { throw WorksheetError.invalidPDF }
        let key = SHA256.hash(data: Data(url.absoluteString.utf8))
            .map { String(format: "%02x", $0) }.joined()
        let destination = directory.appendingPathComponent(key + ".pdf")
        if isReadablePDF(destination) { return destination }

        let request = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 25)
        let (temporary, response) = try await session.download(for: request)
        let files = FileManager.default
        defer { try? files.removeItem(at: temporary) }
        try Task.checkCancellation()
        guard let http = response as? HTTPURLResponse, http.statusCode == 200,
              let finalURL = http.url, finalURL.scheme == "https",
              bbcResourceURL(finalURL.absoluteString) != nil else {
            throw WorksheetError.unavailable
        }
        let size = try temporary.resourceValues(forKeys: [.fileSizeKey]).fileSize ?? 0
        guard size > 0, size <= 20 * 1024 * 1024, isReadablePDF(temporary) else {
            throw WorksheetError.invalidPDF
        }
        if isReadablePDF(destination) { return destination }
        try files.createDirectory(at: directory, withIntermediateDirectories: true)
        var folder = directory
        var values = URLResourceValues()
        values.isExcludedFromBackup = true
        try? folder.setResourceValues(values)
        try Data(contentsOf: temporary).write(to: destination, options: .atomic)
        return destination
    }

    private func isReadablePDF(_ file: URL) -> Bool {
        guard FileManager.default.fileExists(atPath: file.path),
              let pdf = PDFDocument(url: file), !pdf.isLocked else { return false }
        return pdf.pageCount > 0
    }
}

enum WorksheetError: LocalizedError {
    case unavailable, invalidPDF

    var errorDescription: String? {
        switch self {
        case .unavailable: "BBC 暂时无法提供这份练习题。"
        case .invalidPDF: "无法读取 BBC 练习题的 PDF 文件。"
        }
    }
}

#if os(iOS)
import SwiftUI

struct BBCWorksheetPreview: View {
    let source: URL
    @Environment(\.dismiss) private var dismiss
    @State private var document: PDFDocument?
    @State private var error: String?
    @State private var loadAttempt = 0

    var body: some View {
        NavigationStack {
            Group {
                if let document {
                    WorksheetPDFView(document: document)
                        .safeAreaInset(edge: .bottom, spacing: 0) {
                            Label("已保存在此设备，可离线查看", systemImage: "arrow.down.circle")
                                .font(.footnote)
                                .foregroundStyle(.secondary)
                                .frame(maxWidth: .infinity)
                                .padding(8)
                                .background(.regularMaterial)
                        }
                } else if let error {
                    ContentUnavailableView {
                        Label("无法打开练习题", systemImage: "doc.badge.exclamationmark")
                    } description: {
                        Text(error)
                    } actions: {
                        Button("重试") { loadAttempt += 1 }
                            .buttonStyle(.borderedProminent)
                        Link("在浏览器中打开", destination: source)
                    }
                } else {
                    ProgressView("正在准备练习题…")
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                }
            }
            .navigationTitle("BBC 练习题")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("完成") { dismiss() }
                }
            }
        }
        .task(id: loadAttempt) {
            error = nil
            do {
                let file = try await BBCWorksheetStore.shared.localPDF(for: source)
                try Task.checkCancellation()
                guard let pdf = PDFDocument(url: file), pdf.pageCount > 0 else {
                    throw WorksheetError.invalidPDF
                }
                document = pdf
            } catch {
                guard !Task.isCancelled else { return }
                self.error = (error as? URLError) != nil
                    ? "下载失败。首次打开练习题需要联网，请检查网络后重试。"
                    : error.localizedDescription
            }
        }
    }
}

private struct WorksheetPDFView: UIViewRepresentable {
    let document: PDFDocument

    func makeUIView(context: Context) -> PDFView {
        let view = PDFView()
        view.displayMode = .singlePageContinuous
        view.displayDirection = .vertical
        view.document = document
        view.autoScales = true
        view.accessibilityLabel = "BBC 练习题正文"
        return view
    }

    func updateUIView(_ view: PDFView, context: Context) {
        if view.document !== document {
            view.document = document
            view.autoScales = true
        }
    }
}
#endif
