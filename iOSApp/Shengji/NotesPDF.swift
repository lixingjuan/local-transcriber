import Foundation
import PDFKit

// PDFKit can read pages lazily after the coordinated read and folder access end.
final class NotesPDF: Sendable {
    let title: String
    let snapshot: URL

    init(copying url: URL, sourceURL: URL) throws {
        title = sourceURL.deletingPathExtension().lastPathComponent
        snapshot = FileManager.default.temporaryDirectory
            .appendingPathComponent("Shengji-\(UUID().uuidString)").appendingPathExtension("pdf")
        do { try FileManager.default.copyItem(at: url, to: snapshot) }
        catch {
            try? FileManager.default.removeItem(at: snapshot)
            throw error
        }
    }

    deinit { try? FileManager.default.removeItem(at: snapshot) }
}

struct NotesPDFOutlineEntry: Identifiable {
    let id: Int
    let title: String
    let depth: Int
    let destination: PDFDestination?
    let pageNumber: Int?

    static func entries(in document: PDFDocument) -> [Self] {
        guard let root = document.outlineRoot else { return [] }
        var entries: [Self] = []
        func appendChildren(of parent: PDFOutline, depth: Int) {
            guard depth <= 32 else { return }
            for index in 0..<parent.numberOfChildren {
                guard let child = parent.child(at: index) else { continue }
                let destination = child.destination
                let targetPage = destination?.page
                let page = targetPage.map { document.index(for: $0) }
                let pageNumber = page.flatMap { (0..<document.pageCount).contains($0) ? $0 + 1 : nil }
                let label = child.label?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
                if let pageNumber {
                    entries.append(Self(id: entries.count, title: label.isEmpty ? "第 \(pageNumber) 页" : label,
                                        depth: depth, destination: destination, pageNumber: pageNumber))
                } else if !label.isEmpty, child.numberOfChildren > 0 {
                    entries.append(Self(id: entries.count, title: label, depth: depth,
                                        destination: nil, pageNumber: nil))
                }
                appendChildren(of: child, depth: depth + 1)
            }
        }
        appendChildren(of: root, depth: 0)
        return entries.contains { $0.destination != nil } ? entries : []
    }
}

#if os(iOS)
import SwiftUI

struct NotesPDFReader: View {
    let book: NotesPDF
    @State private var document: PDFDocument?
    @State private var opened = false
    @State private var showContents = false
    @State private var jump: NotesPDFJump?

    var body: some View {
        Group {
            if let document, document.isLocked {
                ContentUnavailableView("PDF 受密码保护", systemImage: "lock.doc")
            } else if let document, document.pageCount > 0 {
                NotesPDFPageView(document: document, jump: jump)
                    .safeAreaInset(edge: .bottom, spacing: 0) { controls }
            } else if opened {
                ContentUnavailableView("无法打开 PDF", systemImage: "exclamationmark.triangle")
            } else {
                ProgressView("正在打开 PDF…")
            }
        }
        .task {
            document = PDFDocument(url: book.snapshot)
            opened = true
        }
        .sheet(isPresented: $showContents) {
            if let document {
                NotesPDFContents(document: document, entries: NotesPDFOutlineEntry.entries(in: document)) { destination in
                    jump = NotesPDFJump(destination: destination)
                    showContents = false
                }
            }
        }
    }

    private var controls: some View {
        HStack {
            Button("目录", systemImage: "list.bullet") { showContents = true }
                .frame(minHeight: 44)
            Spacer()
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 8)
        .background(.bar)
    }
}

private struct NotesPDFJump {
    let id = UUID()
    let destination: PDFDestination
}

private struct NotesPDFContents: View {
    @Environment(\.dismiss) private var dismiss
    @State private var page = ""
    let document: PDFDocument
    let entries: [NotesPDFOutlineEntry]
    let select: (PDFDestination) -> Void

    private var pageTarget: PDFPage? {
        guard let number = Int(page), (1...document.pageCount).contains(number) else { return nil }
        return document.page(at: number - 1)
    }

    var body: some View {
        NavigationStack {
            List {
                Section {
                    HStack {
                        TextField("页码（1–\(document.pageCount)）", text: $page)
                            .keyboardType(.numberPad)
                        Button("跳转") {
                            guard let pageTarget else { return }
                            let bounds = pageTarget.bounds(for: .cropBox)
                            select(PDFDestination(page: pageTarget, at: CGPoint(x: bounds.minX, y: bounds.maxY)))
                        }
                        .disabled(pageTarget == nil)
                    }
                }
                if entries.isEmpty {
                    Text("这份 PDF 没有内嵌目录，可以直接输入页码跳转。").foregroundStyle(.secondary)
                }
                ForEach(entries) { entry in
                    Group {
                        if let destination = entry.destination {
                            Button {
                                select(destination)
                            } label: {
                                HStack {
                                    Text(entry.title)
                                    Spacer()
                                    if let page = entry.pageNumber {
                                        Text("\(page)").monospacedDigit().foregroundStyle(.secondary)
                                    }
                                }
                            }
                        } else {
                            Text(entry.title).font(.headline)
                        }
                    }
                    .padding(.leading, CGFloat(min(entry.depth, 6)) * 12)
                }
            }
            .navigationTitle("目录")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement: .cancellationAction) { Button("关闭") { dismiss() } } }
        }
    }
}

private struct NotesPDFPageView: UIViewRepresentable {
    let document: PDFDocument
    let jump: NotesPDFJump?

    func makeCoordinator() -> Coordinator { Coordinator() }

    func makeUIView(context: Context) -> PDFView {
        let view = PDFView()
        view.displayMode = .singlePageContinuous
        view.displayDirection = .vertical
        view.autoScales = true
        view.document = document
        return view
    }

    func updateUIView(_ view: PDFView, context: Context) {
        guard let jump, context.coordinator.lastJump != jump.id else { return }
        context.coordinator.lastJump = jump.id
        view.clearSelection()
        view.go(to: jump.destination)
    }

    static func dismantleUIView(_ view: PDFView, coordinator: Coordinator) {
        view.document = nil
    }

    @MainActor final class Coordinator {
        var lastJump: UUID?
    }
}
#endif
