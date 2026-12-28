import AVFoundation
import CryptoKit
import SwiftUI
import UniformTypeIdentifiers

enum LibraryBook: Sendable {
    case epub(Ebook)
    case pdf(NotesPDF)

    var title: String {
        switch self {
        case let .epub(book): book.summary.title
        case let .pdf(book): book.title
        }
    }
}

struct ReadingLibrarySidebar: View {
    @ObservedObject var model: NotesLibraryModel
    let selection: NoteLocation?
    let selectedBookRowID: String?
    let isActive: Bool
    let select: (NoteLocation) -> Void
    let resetSelection: () -> Void
    let selectBook: (LibraryBook, String) -> Void
    @State private var expandedFolders: Set<String> = []
    @State private var query = ""
    @State private var showingImporter = false
    @State private var loadingBook = false
    @State private var openBookAfterLoading = false
    @State private var bookError: String?
    @FocusState private var searching: Bool

    var body: some View {
        let term = query.trimmingCharacters(in: .whitespacesAndNewlines)
        let rows = model.library?.rows(matching: term, expanded: expandedFolders) ?? []
        VStack(spacing: 0) {
            HStack(spacing: 4) {
                TextField("搜索笔记和电子书", text: $query)
                    .textFieldStyle(.roundedBorder)
                    .focused($searching)
                Menu {
                    Button("选择笔记文件夹", systemImage: "folder") { showingImporter = true }
                    Button("刷新资料", systemImage: "arrow.clockwise") { Task { await model.reload() } }
                } label: {
                    Image(systemName: "ellipsis.circle")
                        .frame(width: 44, height: 44)
                        .contentShape(Rectangle())
                }
                .accessibilityLabel("笔记设置")
            }
            .padding(.leading, 14)
            .padding(.trailing, 8)
            List {
                if let error = model.error { Label(error, systemImage: "exclamationmark.triangle") }
                if loadingBook { ProgressView("正在打开电子书…") }
                if let bookError { Label(bookError, systemImage: "exclamationmark.triangle") }
                if model.bookmark == nil {
                    VStack(alignment: .leading, spacing: 10) {
                        Label("打开知识库", systemImage: "folder").font(.headline)
                        Text("选择存放 Markdown 笔记、EPUB 和 PDF 的文件夹。")
                            .font(.subheadline)
                            .foregroundStyle(.secondary)
                        Button("选择文件夹") { showingImporter = true }.buttonStyle(.bordered)
                    }
                    .padding(.vertical, 8)
                } else if model.library == nil && model.error == nil {
                    ProgressView("正在读取笔记…")
                }
                ForEach(rows) { row in
                    Group {
                        switch row.content {
                        case let .note(note): noteRow(note, showPath: !term.isEmpty)
                        case let .book(file): bookRow(file, showPath: !term.isEmpty)
                        case .folder: folderRow(row.id)
                        }
                    }
                    .padding(.leading, CGFloat(min(row.depth, 6)) * 14)
                    .listRowInsets(EdgeInsets(top: 0, leading: 14, bottom: 0, trailing: 14))
                }
                if let library = model.library {
                    if library.pending > 0 {
                        Label("\(library.pending) 份笔记正在从 iCloud 下载", systemImage: "icloud.and.arrow.down")
                            .foregroundStyle(.secondary)
                    }
                    if library.unreadable > 0 {
                        Label("\(library.unreadable) 份笔记或目录无法读取", systemImage: "exclamationmark.triangle")
                            .foregroundStyle(.secondary)
                    }
                    if rows.isEmpty && library.pending == 0 {
                        Text(term.isEmpty ? "此处没有 Markdown、EPUB 或 PDF 文件" : "找不到匹配的文件")
                            .foregroundStyle(.secondary)
                    }
                }
            }
            .listStyle(.plain)
            .scrollContentBackground(.hidden)
            .scrollDismissesKeyboard(.interactively)
            .refreshable { await model.reload() }
        }
        .fileImporter(isPresented: $showingImporter, allowedContentTypes: [.folder]) { result in
            do {
                try model.connect(to: result.get())
                openBookAfterLoading = false
                expandedFolders = []
                query = ""
                resetSelection()
                Task { await model.reload() }
            } catch {
                model.error = "无法打开文件夹：\(error.localizedDescription)"
            }
        }
        .onChange(of: isActive) { _, active in
            if !active {
                searching = false
                openBookAfterLoading = false
            }
        }
    }

    private func loadBook(_ file: LibraryBookFile) {
        guard !loadingBook else { return }
        bookError = nil
        loadingBook = true
        openBookAfterLoading = true
        Task {
            defer { loadingBook = false }
            do {
                let book = try await model.openBook(file)
                if openBookAfterLoading { selectBook(book, file.id) }
            } catch { bookError = error.localizedDescription }
        }
    }

    private func bookRow(_ file: LibraryBookFile, showPath: Bool) -> some View {
        let selected = selectedBookRowID == file.id
        return Button {
            searching = false
            loadBook(file)
        } label: {
            HStack(alignment: .top, spacing: 8) {
                Image(systemName: file.format == .pdf ? "doc.richtext" : "book")
                    .foregroundStyle(.secondary).accessibilityHidden(true)
                VStack(alignment: .leading, spacing: 4) {
                    Text(file.title)
                    if showPath { Text(file.id).font(.caption).foregroundStyle(.secondary) }
                    else if file.format == .pdf { Text("PDF").font(.caption).foregroundStyle(.secondary) }
                }
                Spacer(minLength: 4)
                if selected { Image(systemName: "checkmark").foregroundStyle(.teal) }
            }
            .frame(minHeight: 44)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .disabled(loadingBook)
        .accessibilityAddTraits(selected ? .isSelected : [])
    }

    private func folderRow(_ path: String) -> some View {
        let expanded = expandedFolders.contains(path)
        return Button {
            if expanded { expandedFolders.remove(path) }
            else { expandedFolders.insert(path) }
        } label: {
            HStack(spacing: 8) {
                Image(systemName: expanded ? "chevron.down" : "chevron.right")
                    .font(.caption.weight(.semibold))
                    .frame(width: 12)
                    .accessibilityHidden(true)
                Label((path as NSString).lastPathComponent, systemImage: "folder")
                Spacer(minLength: 0)
            }
            .frame(minHeight: 44)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityValue(expanded ? "已展开" : "已收起")
    }

    private func noteRow(_ note: LibraryNote, showPath: Bool) -> some View {
        let selected = selection?.path == note.id
        return Button {
            searching = false
            select(NoteLocation(path: note.id))
        } label: {
            HStack(alignment: .top, spacing: 8) {
                Image(systemName: "doc.text")
                    .foregroundStyle(.secondary)
                    .accessibilityHidden(true)
                VStack(alignment: .leading, spacing: 4) {
                    Text(note.title)
                    if note.isEditCopy {
                        Text("iPhone 编辑副本").font(.caption).foregroundStyle(.secondary)
                    }
                    if showPath {
                        Text(note.id).font(.caption).foregroundStyle(.secondary)
                    }
                }
                Spacer(minLength: 4)
                if selected { Image(systemName: "checkmark").foregroundStyle(.teal) }
            }
            .frame(minHeight: 44)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityAddTraits(selected ? .isSelected : [])
    }
}

@MainActor
final class NotesLibraryModel: ObservableObject {
    @Published private(set) var bookmark = UserDefaults.standard.data(forKey: "notesFolderBookmark")
    @Published fileprivate private(set) var library: NotesLibrary?
    @Published var error: String?
    private var reloadID = UUID()

    func note(at location: NoteLocation) -> LibraryNote? {
        library?.notes.first { $0.id == location.path }
    }

    fileprivate func openBook(_ file: LibraryBookFile) async throws -> LibraryBook {
        guard let bookmark else { throw CocoaError(.fileReadNoPermission) }
        return try await Task.detached(priority: .userInitiated) {
            var stale = false
            let root = try URL(resolvingBookmarkData: bookmark, options: .withoutUI,
                               relativeTo: nil, bookmarkDataIsStale: &stale)
            guard root.startAccessingSecurityScopedResource() else { throw CocoaError(.fileReadNoPermission) }
            defer { root.stopAccessingSecurityScopedResource() }
            let url = root.appendingPathComponent(file.id)
            let canonicalRoot = root.resolvingSymlinksInPath().standardizedFileURL.path
            let canonicalFile = url.resolvingSymlinksInPath().standardizedFileURL.path
            guard canonicalFile.hasPrefix(canonicalRoot.hasSuffix("/") ? canonicalRoot : canonicalRoot + "/") else {
                throw CocoaError(.fileReadNoPermission)
            }
            let granted = url.startAccessingSecurityScopedResource()
            defer { if granted { url.stopAccessingSecurityScopedResource() } }
            var coordinationError: NSError?
            var result: Result<LibraryBook, Error>?
            NSFileCoordinator().coordinate(readingItemAt: url, options: [], error: &coordinationError) { readableURL in
                result = Result {
                    switch file.format {
                    case .epub: .epub(try EPUBReader.read(readableURL))
                    case .pdf: .pdf(try NotesPDF(copying: readableURL, sourceURL: url))
                    }
                }
            }
            if let coordinationError { throw coordinationError }
            guard let result else { throw CocoaError(.fileReadUnknown) }
            return try result.get()
        }.value
    }

    func save(_ draft: String, basedOn note: LibraryNote) async throws -> NoteSaveResult {
        guard let bookmark else { throw CocoaError(.fileWriteNoPermission) }
        let result = try await Task.detached(priority: .userInitiated) {
            var stale = false
            let root = try URL(resolvingBookmarkData: bookmark, options: .withoutUI,
                               relativeTo: nil, bookmarkDataIsStale: &stale)
            guard root.startAccessingSecurityScopedResource() else {
                throw CocoaError(.fileWriteNoPermission)
            }
            defer { root.stopAccessingSecurityScopedResource() }
            return try NoteFileWriter.save(draft, basedOn: note, in: root)
        }.value
        Task { await reload() }
        return result
    }

    func connect(to url: URL) throws {
        guard url.startAccessingSecurityScopedResource() else {
            throw CocoaError(.fileReadNoPermission)
        }
        defer { url.stopAccessingSecurityScopedResource() }
        let data = try url.bookmarkData(options: .minimalBookmark)
        reloadID = UUID()
        library = nil
        error = nil
        saveBookmark(data)
    }

    private func saveBookmark(_ data: Data) {
        bookmark = data
        UserDefaults.standard.set(data, forKey: "notesFolderBookmark")
    }

    func reload() async {
        guard let bookmark else { return }
        let id = UUID()
        reloadID = id
        do {
            for attempt in 0..<4 {
                let next = try await NotesLibrary.read(bookmark: bookmark)
                guard reloadID == id && !Task.isCancelled else { return }
                library = next
                error = nil
                if let renewed = next.renewedBookmark { saveBookmark(renewed) }
                if next.pending == 0 || attempt == 3 { break }
                try await Task.sleep(for: .seconds(2))
            }
        } catch is CancellationError {
            return
        } catch {
            guard reloadID == id && !Task.isCancelled else { return }
            self.error = "无法读取知识库。请刷新或重新选择文件夹。"
        }
    }
}

struct LibraryNote: Identifiable, Sendable {
    let id: String
    let title: String
    let markdown: String
    let source: String

    var directory: String { (id as NSString).deletingLastPathComponent }
    var isEditCopy: Bool { (id as NSString).lastPathComponent.contains("（iPhone 编辑副本 ") }

    init(path: String, source: String) {
        id = path
        self.source = source
        let lines = source.split(omittingEmptySubsequences: false, whereSeparator: \.isNewline)
        if lines.first == "---", let end = lines.dropFirst().firstIndex(of: "---") {
            markdown = lines.dropFirst(end + 1).joined(separator: "\n")
        } else {
            markdown = source
        }
        title = markdown.split(separator: "\n").first(where: { $0.hasPrefix("# ") })
            .map { String($0.dropFirst(2)).trimmingCharacters(in: .whitespaces) }
            ?? ((path as NSString).lastPathComponent as NSString).deletingPathExtension
    }

    func matches(_ query: String) -> Bool {
        title.localizedStandardContains(query) || id.localizedStandardContains(query)
            || source.localizedStandardContains(query)
    }
}

private enum NoteMarkdownRenderer {
    static func preservingSourceLineBreaks(in markdown: String) -> String {
        let normalized = markdown
            .replacingOccurrences(of: "\r\n", with: "\n")
            .replacingOccurrences(of: "\r", with: "\n")
        let lines = normalized.split(separator: "\n", omittingEmptySubsequences: false).map(String.init)
        guard lines.count > 1 else { return normalized }

        var rendered = ""
        var fence: Character?
        for index in lines.indices {
            let line = lines[index]
            let marker = fenceMarker(in: line)
            let isInsideFence = fence != nil

            if index < lines.index(before: lines.endIndex) {
                rendered += line
                if !isInsideFence, marker == nil,
                   shouldPreserveBreak(after: line, before: lines[lines.index(after: index)]) {
                    // Foundation follows CommonMark and turns a soft break into a space.
                    // Two trailing spaces make it a visual line break without changing the saved note.
                    rendered += "  "
                }
                rendered += "\n"
            } else {
                rendered += line
            }

            if let marker {
                if fence == marker { fence = nil }
                else if fence == nil { fence = marker }
            }
        }
        return rendered
    }

    private static func fenceMarker(in line: String) -> Character? {
        let trimmed = line.drop(while: { $0 == " " || $0 == "\t" })
        guard let marker = trimmed.first, marker == "`" || marker == "~" else { return nil }
        return trimmed.prefix(while: { $0 == marker }).count >= 3 ? marker : nil
    }

    private static func shouldPreserveBreak(after line: String, before nextLine: String) -> Bool {
        let current = line.trimmingCharacters(in: .whitespaces)
        let next = nextLine.trimmingCharacters(in: .whitespaces)
        guard !current.isEmpty, !next.isEmpty,
              !line.hasSuffix("  "), !line.hasSuffix("\\"),
              !isStandaloneBlock(current), !startsNewBlock(next) else { return false }

        // Pipes on adjacent lines are usually a Markdown table; trailing spaces there
        // can interfere with the table parser and rows already provide their own breaks.
        return !(current.contains("|") && next.contains("|"))
    }

    private static func isStandaloneBlock(_ line: String) -> Bool {
        line.hasPrefix("#") || line.hasPrefix("<") || isRule(line)
    }

    private static func startsNewBlock(_ line: String) -> Bool {
        if line.hasPrefix("#") || line.hasPrefix(">") || line.hasPrefix("<") || isRule(line) {
            return true
        }
        if line.hasPrefix("- ") || line.hasPrefix("* ") || line.hasPrefix("+ ") { return true }
        let prefix = line.prefix(while: { $0.isNumber })
        return !prefix.isEmpty && line.dropFirst(prefix.count).hasPrefix(". ")
    }

    private static func isRule(_ line: String) -> Bool {
        let compact = line.filter { !$0.isWhitespace }
        guard compact.count >= 3, let marker = compact.first,
              marker == "-" || marker == "*" || marker == "_" else { return false }
        return compact.allSatisfy { $0 == marker }
    }
}

enum NoteSaveResult: Sendable {
    case saved
    case savedCopy(path: String)
}

private enum NoteFileWriter {
    static func save(_ draft: String, basedOn note: LibraryNote, in root: URL) throws -> NoteSaveResult {
        let components = note.id.split(separator: "/", omittingEmptySubsequences: false)
        guard !components.contains(where: { $0.isEmpty || $0 == "." || $0 == ".." }) else {
            throw CocoaError(.fileWriteNoPermission)
        }
        let original = root.appendingPathComponent(note.id)
        let parent = original.deletingLastPathComponent()
        let canonicalRoot = root.resolvingSymlinksInPath().standardizedFileURL
        let expectedParent = note.directory.isEmpty
            ? canonicalRoot : canonicalRoot.appendingPathComponent(note.directory).standardizedFileURL
        let manager = FileManager.default
        guard parent.resolvingSymlinksInPath().standardizedFileURL.path == expectedParent.path,
              (try? manager.destinationOfSymbolicLink(atPath: original.path)) == nil else {
            throw CocoaError(.fileWriteNoPermission)
        }
        let fileAccess = original.startAccessingSecurityScopedResource()
        defer { if fileAccess { original.stopAccessingSecurityScopedResource() } }
        let data = Data(draft.utf8)

        if manager.fileExists(atPath: original.path) {
            do {
                let updated = try coordinatedWrite(to: original, options: .forReplacing) { url in
                    let source = try String(contentsOf: url, encoding: .utf8)
                    guard source.utf8.elementsEqual(note.source.utf8) else { return false }
                    try data.write(to: url, options: .atomic)
                    return true
                }
                if updated { return .saved }
            } catch {
                // A rename or deletion can happen after the existence check.
                guard !manager.fileExists(atPath: original.path) else { throw error }
            }
        }

        let suffix = UUID().uuidString
        let base = original.deletingPathExtension().lastPathComponent
        var bytes = 0
        let shortenedBase = base.prefix { character in
            bytes += String(character).utf8.count
            return bytes <= 140
        }
        let name = "\(shortenedBase)（iPhone 编辑副本 \(suffix)）.\(original.pathExtension)"
        let copy = parent.appendingPathComponent(name)
        try coordinatedWrite(to: copy, options: []) { url in
            try data.write(to: url, options: .atomic)
        }
        let relativePath = note.directory.isEmpty ? name : note.directory + "/" + name
        return .savedCopy(path: relativePath)
    }

    private static func coordinatedWrite<Value>(
        to original: URL,
        options: NSFileCoordinator.WritingOptions,
        write: (URL) throws -> Value
    ) throws -> Value {
        var error: NSError?
        var result: Result<Value, Error>?
        NSFileCoordinator().coordinate(writingItemAt: original, options: options, error: &error) { url in
            result = Result { try write(url) }
        }
        if let error { throw error }
        guard let result else { throw CocoaError(.fileWriteUnknown) }
        return try result.get()
    }
}

struct NoteEditorView: View {
    let note: LibraryNote
    let library: NotesLibraryModel
    @Environment(\.dismiss) private var dismiss
    @State private var draft: String
    @State private var saving = false
    @State private var confirmDiscard = false
    @State private var copyPath: String?
    @State private var saveError: String?

    init(note: LibraryNote, library: NotesLibraryModel) {
        self.note = note
        self.library = library
        _draft = State(initialValue: note.source)
    }

    private var hasChanges: Bool { !draft.utf8.elementsEqual(note.source.utf8) }

    var body: some View {
        NavigationStack {
            TextEditor(text: $draft)
                .font(.body.monospaced())
                .padding(.horizontal, 10)
                .accessibilityLabel("Markdown 正文")
                .disabled(saving || copyPath != nil)
                .navigationTitle("编辑笔记")
                .navigationBarTitleDisplayMode(.inline)
                .toolbar {
                    ToolbarItem(placement: .cancellationAction) {
                        Button("取消") {
                            if hasChanges { confirmDiscard = true }
                            else { dismiss() }
                        }
                        .disabled(saving || copyPath != nil)
                    }
                    ToolbarItem(placement: .confirmationAction) {
                        if saving { ProgressView() }
                        else {
                            Button("保存", action: save)
                                .disabled(!hasChanges || copyPath != nil)
                        }
                    }
                }
                .confirmationDialog("放弃修改？", isPresented: $confirmDiscard, titleVisibility: .visible) {
                    Button("放弃修改", role: .destructive) { dismiss() }
                    Button("继续编辑", role: .cancel) {}
                }
                .alert("已保存编辑副本", isPresented: Binding(
                    get: { copyPath != nil },
                    set: { if !$0 { copyPath = nil } }
                )) {
                    Button("完成") { dismiss() }
                } message: {
                    Text("原笔记已有更新。你的修改保存在同一笔记库的副本中：\n\(copyPath ?? "")")
                }
                .alert("保存失败", isPresented: Binding(
                    get: { saveError != nil },
                    set: { if !$0 { saveError = nil } }
                )) {
                    Button("继续编辑", role: .cancel) {}
                } message: {
                    Text("修改仍在编辑器里。\(saveError ?? "")")
                }
        }
        .interactiveDismissDisabled(hasChanges || saving)
    }

    private func save() {
        saving = true
        Task {
            defer { saving = false }
            do {
                switch try await library.save(draft, basedOn: note) {
                case .saved: dismiss()
                case let .savedCopy(path): copyPath = path
                }
            } catch {
                saveError = error.localizedDescription
            }
        }
    }
}

private struct LibraryBookFile: Identifiable, Sendable {
    enum Format: String, Sendable { case epub, pdf }
    let id: String
    let format: Format
    var directory: String { (id as NSString).deletingLastPathComponent }
    var title: String { ((id as NSString).lastPathComponent as NSString).deletingPathExtension }
}

private struct NotesTreeRow: Identifiable {
    enum Content { case folder, note(LibraryNote), book(LibraryBookFile) }

    let id: String
    let depth: Int
    let content: Content

    var title: String {
        switch content {
        case .folder: (id as NSString).lastPathComponent
        case let .note(note): note.title
        case let .book(book): book.title
        }
    }
}

private struct NotesLibrary: Sendable {
    let notes: [LibraryNote]
    let books: [LibraryBookFile]
    let folders: [String]
    let pending: Int
    let unreadable: Int
    let renewedBookmark: Data?

    func rows(matching term: String, expanded: Set<String>) -> [NotesTreeRow] {
        func fileRows(notes: [LibraryNote], books: [LibraryBookFile], depth: Int) -> [NotesTreeRow] {
            let rows = notes.map { NotesTreeRow(id: $0.id, depth: depth, content: .note($0)) }
                + books.map { NotesTreeRow(id: $0.id, depth: depth, content: .book($0)) }
            return rows.sorted { $0.title.localizedStandardCompare($1.title) == .orderedAscending }
        }
        if !term.isEmpty {
            return fileRows(notes: notes.filter { $0.matches(term) },
                            books: books.filter { $0.id.localizedStandardContains(term) }, depth: 0)
        }
        let foldersByParent = Dictionary(grouping: folders) { ($0 as NSString).deletingLastPathComponent }
        let notesByFolder = Dictionary(grouping: notes, by: \.directory)
        let booksByFolder = Dictionary(grouping: books, by: \.directory)
        var rows: [NotesTreeRow] = []
        func appendRows(in directory: String, depth: Int) {
            for folder in foldersByParent[directory, default: []] {
                rows.append(NotesTreeRow(id: folder, depth: depth, content: .folder))
                if expanded.contains(folder) { appendRows(in: folder, depth: depth + 1) }
            }
            rows += fileRows(notes: notesByFolder[directory, default: []],
                             books: booksByFolder[directory, default: []], depth: depth)
        }
        appendRows(in: "", depth: 0)
        return rows
    }

    static func read(bookmark: Data) async throws -> Self {
        let task = Task.detached(priority: .userInitiated) { try scan(bookmark: bookmark) }
        return try await withTaskCancellationHandler {
            try await task.value
        } onCancel: {
            task.cancel()
        }
    }

    private static func scan(bookmark: Data) throws -> Self {
        var stale = false
        let root = try URL(resolvingBookmarkData: bookmark, options: .withoutUI,
                           relativeTo: nil, bookmarkDataIsStale: &stale)
        guard root.startAccessingSecurityScopedResource() else {
            throw CocoaError(.fileReadNoPermission)
        }
        defer { root.stopAccessingSecurityScopedResource() }

        let keys: Set<URLResourceKey> = [.isDirectoryKey, .isPackageKey, .isRegularFileKey, .isSymbolicLinkKey,
                                        .ubiquitousItemDownloadingStatusKey]
        var files: [(String, URL, Bool)] = []
        var books: [LibraryBookFile] = []
        var folders: [String] = []
        var unreadable = 0
        var error: NSError?
        NSFileCoordinator().coordinate(readingItemAt: root, options: .immediatelyAvailableMetadataOnly,
                                       error: &error) { directory in
            let directoryPath = directory.standardizedFileURL.path
            let prefix = directoryPath.hasSuffix("/") ? directoryPath : directoryPath + "/"
            guard let entries = FileManager.default.enumerator(
                at: directory, includingPropertiesForKeys: Array(keys),
                options: [.skipsHiddenFiles, .skipsPackageDescendants],
                errorHandler: { _, _ in unreadable += 1; return true }
            ) else {
                unreadable += 1
                return
            }
            for case let file as URL in entries {
                if Task.isCancelled { break }
                let filePath = file.standardizedFileURL.path
                guard filePath.hasPrefix(prefix) else { continue }
                do {
                    let values = try file.resourceValues(forKeys: keys)
                    guard values.isSymbolicLink != true else { continue }
                    let relativePath = String(filePath.dropFirst(prefix.count))
                    if values.isDirectory == true && values.isPackage != true {
                        folders.append(relativePath)
                    } else if values.isRegularFile == true,
                              let format = LibraryBookFile.Format(rawValue: file.pathExtension.lowercased()) {
                        books.append(LibraryBookFile(id: relativePath, format: format))
                    } else if values.isRegularFile == true
                                && ["md", "markdown"].contains(file.pathExtension.lowercased()) {
                        files.append((relativePath, file, values.ubiquitousItemDownloadingStatus == .notDownloaded))
                    }
                } catch {
                    unreadable += 1
                }
            }
        }
        if let error { throw error }

        var notes: [LibraryNote] = []
        var pending = 0
        for (path, file, needsDownload) in files {
            try Task.checkCancellation()
            let fileAccess = file.startAccessingSecurityScopedResource()
            defer { if fileAccess { file.stopAccessingSecurityScopedResource() } }
            if needsDownload {
                do {
                    try FileManager.default.startDownloadingUbiquitousItem(at: file)
                    pending += 1
                } catch {
                    unreadable += 1
                }
                continue
            }
            var source: String?
            NSFileCoordinator().coordinate(readingItemAt: file, options: [], error: nil) { url in
                source = try? String(contentsOf: url, encoding: .utf8)
            }
            if let source { notes.append(LibraryNote(path: path, source: source)) }
            else { unreadable += 1 }
        }
        return Self(notes: notes, books: books,
                    folders: folders.sorted { $0.localizedStandardCompare($1) == .orderedAscending },
                    pending: pending, unreadable: unreadable,
                    renewedBookmark: stale ? try? root.bookmarkData(options: .minimalBookmark) : nil)
    }
}

struct NoteLocation: Hashable {
    static let host = "shengji-notes.invalid"
    let path: String
    var anchor: String?

    var baseURL: URL? {
        var parts = URLComponents()
        parts.scheme = "https"
        parts.host = Self.host
        parts.path = "/" + path
        return parts.url
    }

    init(path: String, anchor: String? = nil) {
        self.path = path
        self.anchor = anchor
    }

    init?(link: URL) {
        let url = link.absoluteURL
        guard url.host == Self.host, let parts = URLComponents(url: url, resolvingAgainstBaseURL: true)
        else { return nil }
        path = String(parts.path.dropFirst())
        anchor = parts.fragment
    }
}

struct NoteReadingView: View {
    let note: LibraryNote
    let initialAnchor: String?
    let openNote: (NoteLocation) -> Bool
    private let content: [MarkdownBlock]
    private let spokenBlocks: [Int]
    private let speechIndex: [Int: Int]
    @StateObject private var narrator: EbookNarrator
    @State private var missingLink = false
    @State private var showChapters = false
    @State private var pendingChapter: Int?
    @State private var pickingParagraph = false

    init(note: LibraryNote, initialAnchor: String?, openNote: @escaping (NoteLocation) -> Bool) {
        self.note = note
        self.initialAnchor = initialAnchor
        self.openNote = openNote
        let content = Self.blocks(for: note)
        self.content = content
        let spoken = content.enumerated().compactMap { index, block in
            block.speechText.map { (index, $0) }
        }
        spokenBlocks = spoken.map(\.0)
        speechIndex = Dictionary(uniqueKeysWithValues: spoken.enumerated().map { ($0.element.0, $0.offset) })
        _narrator = StateObject(wrappedValue: Self.makeNarrator(for: note, paragraphs: spoken.map { [$0.1] }))
    }

    private static func makeNarrator(for note: LibraryNote, paragraphs: [[String]]) -> EbookNarrator {
        let hash = SHA256.hash(data: Data("\(note.id)\u{0}\(note.markdown)".utf8))
            .map { String(format: "%02x", $0) }.joined()
        let book = Ebook(summary: .init(id: "markdown-\(hash)", title: note.title, author: ""), language: nil,
                         chapters: [.init(title: note.title, paragraphs: paragraphs)])
        return EbookNarrator(book: book)
    }

    var body: some View {
        let chapters = content.enumerated().compactMap { index, block -> NoteChapter? in
            guard case let .header(level) = block.intents.first else { return nil }
            return NoteChapter(id: index, level: level, title: String(block.text.characters))
        }
        ScrollViewReader { scroll in
            VStack(spacing: 0) {
                if !chapters.isEmpty {
                    Button { showChapters = true } label: {
                        HStack(spacing: 10) {
                            Label("章节", systemImage: "list.bullet")
                            Spacer()
                            Image(systemName: "chevron.down").accessibilityHidden(true)
                        }
                        .font(.subheadline.weight(.medium))
                        .padding(.horizontal, 12)
                        .frame(minHeight: 44)
                        .background(.primary.opacity(0.06), in: RoundedRectangle(cornerRadius: 10))
                    }
                    .buttonStyle(.plain)
                    .padding(.horizontal, 16)
                    .padding(.top, 8)
                }
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 0) {
                        ForEach(Array(content.enumerated()), id: \.offset) { index, block in
                            let previous = index > 0 ? content[index - 1] : nil
                            let next = index + 1 < content.count ? content[index + 1] : nil
                            let spacing = previous.map { block.spacing(after: $0) } ?? 0
                            let quoteStart = block.sharedQuoteDepth(with: previous)
                            let quoteEnd = block.sharedQuoteDepth(with: next)
                            block.view
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .background {
                                    if narrator.playing, let paragraph = speechIndex[index],
                                       paragraph == narrator.position.paragraph {
                                        RoundedRectangle(cornerRadius: 6).fill(Color.accentColor.opacity(0.13))
                                    }
                                }
                                .overlay {
                                    if pickingParagraph, let paragraph = speechIndex[index] {
                                        Button {
                                            pickingParagraph = false
                                            narrator.selectParagraph(paragraph)
                                        } label: {
                                            RoundedRectangle(cornerRadius: 6)
                                                .fill(Color.accentColor.opacity(0.08))
                                                .contentShape(Rectangle())
                                        }
                                        .buttonStyle(.plain)
                                        .accessibilityLabel("从此段朗读")
                                        .accessibilityHint(String(block.text.characters.prefix(80)))
                                    }
                                }
                                .padding(.top, spacing + block.quoteTopPadding(sharedDepth: quoteStart))
                                .padding(.bottom, block.quoteBottomPadding(sharedDepth: quoteEnd))
                                .background {
                                    block.quoteFrame(topSpacing: spacing, sharedStart: quoteStart, sharedEnd: quoteEnd)
                                }
                                .id(index)
                        }
                    }
                    .frame(maxWidth: 680, alignment: .leading)
                    .padding(20)
                    .frame(maxWidth: .infinity)
                }
                .textSelection(.enabled)
                .environment(\.openURL, OpenURLAction { url in
                    if let target = NoteLocation(link: url) {
                        if target.path == note.id, let anchor = target.anchor {
                            if let index = content.firstIndex(where: { $0.anchor == anchor }) {
                                scroll.scrollTo(index, anchor: .top)
                            }
                        } else if !openNote(target) {
                            missingLink = true
                        }
                        return .handled
                    }
                    return ["http", "https", "mailto"].contains(url.scheme?.lowercased() ?? "")
                        ? .systemAction : .discarded
                })
                .task(id: initialAnchor) {
                    if let initialAnchor, let index = content.firstIndex(where: { $0.anchor == initialAnchor }) {
                        scroll.scrollTo(index, anchor: .top)
                    }
                }
                .onChange(of: narrator.position.paragraph) { _, paragraph in
                    if narrator.playing, spokenBlocks.indices.contains(paragraph) {
                        scroll.scrollTo(spokenBlocks[paragraph], anchor: .center)
                    }
                }
                .onChange(of: narrator.playing) { _, playing in
                    let paragraph = narrator.position.paragraph
                    if playing, spokenBlocks.indices.contains(paragraph) {
                        scroll.scrollTo(spokenBlocks[paragraph], anchor: .center)
                    }
                }
            }
            .sheet(isPresented: $showChapters, onDismiss: {
                guard let chapter = pendingChapter else { return }
                pendingChapter = nil
                scroll.scrollTo(chapter, anchor: .top)
            }) {
                NavigationStack {
                    List(chapters) { chapter in
                        Button {
                            pendingChapter = chapter.id
                            showChapters = false
                        } label: {
                            Text(chapter.title)
                                .font(chapter.level <= 2 ? .body : .subheadline)
                                .fontWeight(chapter.level == 1 ? .bold : chapter.level == 2 ? .semibold : .regular)
                                .padding(.leading, CGFloat(chapter.level - 1) * 12)
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .frame(minHeight: 44)
                                .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        .listRowInsets(EdgeInsets(top: 0, leading: 16, bottom: 0, trailing: 16))
                    }
                    .listStyle(.plain)
                    .navigationTitle("章节")
                    .navigationBarTitleDisplayMode(.inline)
                    .toolbar {
                        ToolbarItem(placement: .confirmationAction) {
                            Button("完成") { showChapters = false }
                        }
                    }
                }
                .presentationDetents([.medium, .large])
                .presentationDragIndicator(.visible)
            }
        }
        .safeAreaInset(edge: .bottom, spacing: 0) {
            if !spokenBlocks.isEmpty { playbackBar }
        }
        .alert("找不到链接的笔记", isPresented: $missingLink) {
            Button("好", role: .cancel) {}
        } message: {
            Text("请确认目标笔记位于同一个知识库，并已同步到这台设备。")
        }
        .alert("朗读", isPresented: Binding(get: { narrator.error != nil }, set: { if !$0 { narrator.error = nil } })) {
            Button("好", role: .cancel) {}
        } message: { Text(narrator.error ?? "") }
        .onReceive(NotificationCenter.default.publisher(for: AVAudioSession.interruptionNotification)) { event in
            if event.userInfo?[AVAudioSessionInterruptionTypeKey] as? UInt == AVAudioSession.InterruptionType.began.rawValue {
                narrator.pause()
            }
        }
        .onReceive(NotificationCenter.default.publisher(for: AVAudioSession.routeChangeNotification)) { event in
            if event.userInfo?[AVAudioSessionRouteChangeReasonKey] as? UInt == AVAudioSession.RouteChangeReason.oldDeviceUnavailable.rawValue {
                narrator.pause()
            }
        }
        .onDisappear { narrator.close() }
    }

    private var playbackBar: some View {
        HStack {
            Button(pickingParagraph ? "取消选段" : "选段", systemImage: pickingParagraph ? "xmark" : "text.line.first.and.arrowtriangle.forward") {
                if !pickingParagraph { narrator.pause() }
                pickingParagraph.toggle()
            }
            .accessibilityHint("点选后，轻点正文段落开始朗读")
            Spacer(minLength: 8)
            Button(narrator.playing ? "暂停" : "朗读", systemImage: narrator.playing ? "pause.fill" : "play.fill") {
                pickingParagraph = false
                narrator.toggle()
            }
            .buttonStyle(.borderedProminent)
            Spacer(minLength: 8)
            Menu {
                Picker("朗读语速", selection: Binding(get: { narrator.rate }, set: narrator.setRate)) {
                    ForEach(EbookNarrator.rates, id: \.self) { rate in
                        Text("\(rate.formatted())×").tag(rate)
                    }
                }
            } label: {
                Text("\(narrator.rate.formatted())×").monospacedDigit().frame(minWidth: 44, minHeight: 44)
            }
            .accessibilityLabel("朗读语速")
            .accessibilityValue("\(narrator.rate.formatted()) 倍")
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 6)
        .background(.bar)
    }

    private static func blocks(for note: LibraryNote) -> [MarkdownBlock] {
        let base = NoteLocation(path: note.id).baseURL
        let renderedMarkdown = NoteMarkdownRenderer.preservingSourceLineBreaks(in: note.markdown)
        guard let parsed = try? AttributedString(markdown: renderedMarkdown, baseURL: base)
        else { return [MarkdownBlock(id: -1, intents: [], text: AttributedString(note.markdown), parsed: false)] }

        var result: [MarkdownBlock] = []
        var displayedListItems: Set<Int> = []
        for run in parsed.runs {
            let components = run.presentationIntent?.components ?? []
            let row = components.first {
                switch $0.kind {
                case .tableHeaderRow, .tableRow: return true
                default: return false
                }
            }
            let table = components.first { if case .table = $0.kind { true } else { false } }
            let id = table?.identity ?? components.first?.identity ?? -1
            let text = AttributedString(parsed[run.range])
            if result.last?.id != id {
                let listItems = components.indices.filter {
                    if case .listItem = components[$0].kind { return true }
                    return false
                }
                var listItem: MarkdownListItem?
                if let index = listItems.first, case let .listItem(ordinal) = components[index].kind {
                    let container = components.dropFirst(index + 1).first?.kind
                    listItem = MarkdownListItem(
                        marker: container == .orderedList ? "\(ordinal)." : "•",
                        depth: listItems.count,
                        showsMarker: displayedListItems.insert(components[index].identity).inserted
                    )
                }
                let quoteIDs = components.reversed().compactMap { component in
                    component.kind == .blockQuote ? component.identity : nil
                }
                result.append(MarkdownBlock(id: id, intents: table.map { [$0.kind] } ?? components.map(\.kind),
                                            listItem: listItem, quoteIDs: quoteIDs))
            }
            if let row, case let .tableCell(column) = components.first?.kind {
                result[result.count - 1].appendCell(text, row: row.identity, column: column,
                                                   isHeader: row.kind == .tableHeaderRow)
            } else if table == nil {
                result[result.count - 1].text.append(text)
            }
        }
        return result
    }
}

private struct NoteChapter: Identifiable {
    let id: Int
    let level: Int
    let title: String
}

private struct MarkdownTableRow: Identifiable {
    let id: Int
    let isHeader: Bool
    var cells: [Int: AttributedString] = [:]
}

private struct MarkdownListItem {
    let marker: String
    let depth: Int
    let showsMarker: Bool
}

private struct MarkdownBlock {
    // Match the desktop quote frame and adapt its colors for dark appearance.
    private static let quoteInset: CGFloat = 12
    private static let quoteTopInset: CGFloat = 8
    private static let quoteBottomInset: CGFloat = 3
    private static let quoteFill = Color(uiColor: UIColor { traits in
        traits.userInterfaceStyle == .dark
            ? UIColor(red: 37 / 255, green: 40 / 255, blue: 44 / 255, alpha: 1)
            : UIColor(red: 248 / 255, green: 249 / 255, blue: 250 / 255, alpha: 1)
    })
    private static let quoteRule = Color(uiColor: UIColor { traits in
        traits.userInterfaceStyle == .dark
            ? UIColor(red: 101 / 255, green: 117 / 255, blue: 137 / 255, alpha: 1)
            : UIColor(red: 197 / 255, green: 210 / 255, blue: 223 / 255, alpha: 1)
    })

    let id: Int
    let intents: [PresentationIntent.Kind]
    var text = AttributedString()
    private var tableRows: [MarkdownTableRow] = []
    private let parsed: Bool
    private let listItem: MarkdownListItem?
    private let quoteIDs: [Int]

    init(id: Int, intents: [PresentationIntent.Kind], text: AttributedString = AttributedString(),
         parsed: Bool = true, listItem: MarkdownListItem? = nil, quoteIDs: [Int] = []) {
        self.id = id
        self.intents = intents
        self.text = text
        self.parsed = parsed
        self.listItem = listItem
        self.quoteIDs = quoteIDs
    }

    var speechText: String? {
        guard parsed else { return nil }
        return MarkdownSpeech.text(from: text, intents: intents)
    }

    mutating func appendCell(_ value: AttributedString, row: Int, column: Int, isHeader: Bool) {
        if tableRows.last?.id != row {
            tableRows.append(MarkdownTableRow(id: row, isHeader: isHeader))
        }
        tableRows[tableRows.count - 1].cells[column, default: AttributedString()].append(value)
    }

    var anchor: String {
        guard case .header = intents.first else { return "block-\(id)" }
        return String(text.characters).lowercased().filter {
            $0.isLetter || $0.isNumber || $0 == "-" || $0 == "_" || $0 == " "
        }.replacingOccurrences(of: " ", with: "-")
    }

    private var headingLevel: Int? {
        guard case let .header(level) = intents.first else { return nil }
        return level
    }

    private var headingFont: Font {
        switch headingLevel {
        case 1: return .title.bold()
        case 2: return .title2.weight(.semibold)
        case 3: return .title3.weight(.semibold)
        default: return .headline
        }
    }

    func spacing(after previous: MarkdownBlock) -> CGFloat {
        if let level = headingLevel {
            if previous.headingLevel != nil { return 16 }
            switch level {
            case 1: return 36
            case 2: return 30
            default: return 24
            }
        }
        if previous.headingLevel != nil { return 16 }
        if quoteIDs != previous.quoteIDs { return 10 }
        if listItem != nil && previous.listItem != nil { return 6 }
        return quoteIDs.isEmpty ? 12 : 4
    }

    func sharedQuoteDepth(with neighbor: MarkdownBlock?) -> Int {
        zip(quoteIDs, neighbor?.quoteIDs ?? []).prefix { $0.0 == $0.1 }.count
    }

    func quoteTopPadding(sharedDepth: Int) -> CGFloat {
        CGFloat(quoteIDs.count - sharedDepth) * Self.quoteTopInset
    }

    func quoteBottomPadding(sharedDepth: Int) -> CGFloat {
        CGFloat(quoteIDs.count - sharedDepth) * Self.quoteBottomInset
    }

    @ViewBuilder func quoteFrame(topSpacing: CGFloat, sharedStart: Int, sharedEnd: Int) -> some View {
        if !quoteIDs.isEmpty {
            Canvas { context, size in
                // Span the gaps within a quote while drawing its corners only at its endpoints.
                for depth in quoteIDs.indices {
                    let opens = depth >= sharedStart
                    let closes = depth >= sharedEnd
                    let inset = CGFloat(depth) * Self.quoteInset
                    let top = opens ? topSpacing + CGFloat(depth - sharedStart) * Self.quoteTopInset : 0
                    let bottom = size.height - CGFloat(max(0, depth - sharedEnd)) * Self.quoteBottomInset
                    let rect = CGRect(x: inset, y: top, width: size.width - 2 * inset, height: bottom - top)
                    guard rect.width > 0, rect.height > 0 else { continue }
                    let radius = min(6, rect.width, rect.height / 2)
                    let frame = UnevenRoundedRectangle(
                        bottomTrailingRadius: closes ? radius : 0,
                        topTrailingRadius: opens ? radius : 0,
                        style: .circular
                    )
                    context.fill(frame.path(in: rect), with: .color(Self.quoteFill))
                    let rule = CGRect(x: rect.minX, y: rect.minY, width: min(3, rect.width), height: rect.height)
                    context.fill(Path(rule), with: .color(Self.quoteRule))
                }
            }
            .allowsHitTesting(false)
            .accessibilityHidden(true)
        }
    }

    var view: some View {
        listView.padding(.horizontal, CGFloat(quoteIDs.count) * Self.quoteInset)
    }

    @ViewBuilder private var listView: some View {
        if let listItem {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Text(listItem.marker)
                    .font(.body)
                    .foregroundStyle(.secondary)
                    .fixedSize()
                    .opacity(listItem.showsMarker ? 1 : 0)
                    .accessibilityHidden(!listItem.showsMarker)
                blockView
            }
            .padding(.leading, CGFloat(listItem.depth) * 16)
        } else {
            blockView
        }
    }

    private func styledText(_ value: AttributedString, font: Font) -> Text {
        var styled = value
        // Keep the surrounding font and apply bold only to the Markdown strong runs.
        for run in value.runs {
            guard let intent = run.inlinePresentationIntent, intent.contains(.stronglyEmphasized) else { continue }
            let bold = font.bold()
            styled[run.range].font = intent.contains(.emphasized) ? bold.italic() : bold
        }
        return Text(styled).font(font)
    }

    @ViewBuilder private var blockView: some View {
        switch intents.first {
        case let .table(columns):
            tableView(columns: columns)
        case .header:
            styledText(text, font: headingFont)
                .accessibilityAddTraits(.isHeader)
        case .codeBlock:
            ScrollView(.horizontal) {
                Text(text).font(.system(.footnote, design: .monospaced)).padding(12)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(.quaternary, in: RoundedRectangle(cornerRadius: 8))
        case .thematicBreak:
            Divider()
        default:
            styledText(text, font: .body)
                .lineSpacing(4)
                .foregroundStyle(Color.primary.opacity(0.82))
        }
    }

    private func tableView(columns: [PresentationIntent.TableColumn]) -> some View {
        let width: CGFloat = columns.count == 1 ? 300 : columns.count == 2 ? 152 : 168
        return ScrollView(.horizontal) {
            VStack(spacing: 0) {
                ForEach(tableRows) { row in
                    if row.id != tableRows.first?.id { Divider() }
                    HStack(alignment: .top, spacing: 0) {
                        ForEach(columns.indices, id: \.self) { index in
                            let alignment = columns[index].alignment
                            styledText(row.cells[index] ?? AttributedString(),
                                       font: row.isHeader ? .subheadline.weight(.semibold) : .subheadline)
                                .multilineTextAlignment(alignment == .center ? .center : alignment == .right ? .trailing : .leading)
                                .fixedSize(horizontal: false, vertical: true)
                                .padding(.horizontal, 12)
                                .padding(.vertical, 10)
                                .frame(width: width, alignment: alignment == .center ? .center : alignment == .right ? .trailing : .leading)
                                .accessibilityAddTraits(row.isHeader ? .isHeader : [])
                        }
                    }
                    .background(row.isHeader ? Color.teal.opacity(0.12) : Color(.secondarySystemGroupedBackground))
                }
            }
            .frame(width: CGFloat(columns.count) * width)
            .clipShape(RoundedRectangle(cornerRadius: 10))
            .overlay {
                RoundedRectangle(cornerRadius: 10).strokeBorder(.separator, lineWidth: 0.5)
                    .allowsHitTesting(false)
            }
        }
        .defaultScrollAnchor(.leading)
    }
}
