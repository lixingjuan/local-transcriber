import SwiftUI
import UniformTypeIdentifiers

struct NotesSidebar: View {
    @ObservedObject var model: NotesLibraryModel
    let selection: NoteLocation?
    let isActive: Bool
    let select: (NoteLocation) -> Void
    let resetSelection: () -> Void
    @State private var expandedFolders: Set<String> = []
    @State private var query = ""
    @State private var choosingFolder = false
    @FocusState private var searching: Bool

    var body: some View {
        let term = query.trimmingCharacters(in: .whitespacesAndNewlines)
        let rows = model.library?.rows(matching: term, expanded: expandedFolders) ?? []
        VStack(spacing: 0) {
            if model.bookmark != nil {
                HStack(spacing: 4) {
                    TextField("搜索全部笔记", text: $query)
                        .textFieldStyle(.roundedBorder)
                        .focused($searching)
                    Menu {
                        Button("刷新笔记", systemImage: "arrow.clockwise") { Task { await model.reload() } }
                        Button("选择文件夹", systemImage: "folder") { choosingFolder = true }
                    } label: {
                        Image(systemName: "ellipsis.circle")
                            .frame(width: 44, height: 44)
                            .contentShape(Rectangle())
                    }
                    .accessibilityLabel("笔记设置")
                }
                .padding(.leading, 14)
                .padding(.trailing, 8)
            }
            List {
                if let error = model.error {
                    Section { Label(error, systemImage: "exclamationmark.triangle") }
                }
                if model.bookmark == nil {
                    VStack(alignment: .leading, spacing: 10) {
                        Label("打开知识库", systemImage: "folder").font(.headline)
                        Text("选择 iCloud Drive 中存放 Markdown 笔记的文件夹。")
                            .font(.subheadline)
                            .foregroundStyle(.secondary)
                        Button("选择文件夹") { choosingFolder = true }.buttonStyle(.bordered)
                    }
                    .padding(.vertical, 8)
                } else if model.library == nil && model.error == nil {
                    ProgressView("正在读取笔记…")
                }
                ForEach(rows) { row in
                    Group {
                        if let note = row.note { noteRow(note, showPath: !term.isEmpty) }
                        else { folderRow(row.id) }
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
                        Text(term.isEmpty ? "此处没有 Markdown 笔记" : "找不到匹配的笔记")
                            .foregroundStyle(.secondary)
                    }
                }
            }
            .listStyle(.plain)
            .scrollContentBackground(.hidden)
            .scrollDismissesKeyboard(.interactively)
            .refreshable { await model.reload() }

        }
        .fileImporter(isPresented: $choosingFolder, allowedContentTypes: [.folder]) { result in
            do {
                try model.connect(to: result.get())
                expandedFolders = []
                query = ""
                resetSelection()
                Task { await model.reload() }
            } catch {
                model.error = "无法打开文件夹：\(error.localizedDescription)"
            }
        }
        .onChange(of: isActive) { _, active in
            if !active { searching = false }
        }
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

private struct NotesTreeRow: Identifiable {
    let id: String
    let depth: Int
    var note: LibraryNote?
}

private struct NotesLibrary: Sendable {
    let notes: [LibraryNote]
    let folders: [String]
    let pending: Int
    let unreadable: Int
    let renewedBookmark: Data?

    func rows(matching term: String, expanded: Set<String>) -> [NotesTreeRow] {
        if !term.isEmpty {
            return notes.filter { $0.matches(term) }.map { NotesTreeRow(id: $0.id, depth: 0, note: $0) }
        }
        let foldersByParent = Dictionary(grouping: folders) { ($0 as NSString).deletingLastPathComponent }
        let notesByFolder = Dictionary(grouping: notes, by: \.directory)
        var rows: [NotesTreeRow] = []
        func appendRows(in directory: String, depth: Int) {
            for folder in foldersByParent[directory, default: []] {
                rows.append(NotesTreeRow(id: folder, depth: depth))
                if expanded.contains(folder) { appendRows(in: folder, depth: depth + 1) }
            }
            for note in notesByFolder[directory, default: []] {
                rows.append(NotesTreeRow(id: note.id, depth: depth, note: note))
            }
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
        return Self(notes: notes.sorted { $0.title.localizedStandardCompare($1.title) == .orderedAscending },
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
    @State private var missingLink = false
    @State private var showChapters = false
    @State private var pendingChapter: Int?

    var body: some View {
        let content = blocks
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
                            block.view
                                .padding(.top, index == 0 ? 0 : block.spacing(after: content[index - 1]))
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
        .alert("找不到链接的笔记", isPresented: $missingLink) {
            Button("好", role: .cancel) {}
        } message: {
            Text("请确认目标笔记位于同一个知识库，并已同步到这台设备。")
        }
    }

    private var blocks: [MarkdownBlock] {
        let base = NoteLocation(path: note.id).baseURL
        let renderedMarkdown = NoteMarkdownRenderer.preservingSourceLineBreaks(in: note.markdown)
        guard let parsed = try? AttributedString(markdown: renderedMarkdown, baseURL: base)
        else { return [MarkdownBlock(id: -1, intents: [], text: AttributedString(note.markdown))] }

        var result: [MarkdownBlock] = []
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
                result.append(MarkdownBlock(id: id, intents: table.map { [$0.kind] } ?? components.map(\.kind)))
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

private struct MarkdownBlock {
    let id: Int
    let intents: [PresentationIntent.Kind]
    var text = AttributedString()
    private var tableRows: [MarkdownTableRow] = []

    init(id: Int, intents: [PresentationIntent.Kind], text: AttributedString = AttributedString()) {
        self.id = id
        self.intents = intents
        self.text = text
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

    private var isListItem: Bool {
        intents.contains { if case .listItem = $0 { return true }; return false }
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
        if isListItem && previous.isListItem { return 6 }
        return 12
    }

    @ViewBuilder var view: some View {
        switch intents.first {
        case let .table(columns):
            tableView(columns: columns)
        case .header:
            Text(text)
                .font(headingFont)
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
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                if let item = intents.first(where: { if case .listItem = $0 { true } else { false } }),
                   case let .listItem(ordinal) = item {
                    Text(intents.contains(.orderedList) ? "\(ordinal)." : "•")
                        .foregroundStyle(.secondary)
                }
                Text(text).lineSpacing(4)
            }
            .font(.body)
            .padding(.leading, intents.contains(.blockQuote) ? 12 : 0)
            .foregroundStyle(intents.contains(.blockQuote) ? Color.secondary : Color.primary.opacity(0.82))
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
                            Text(row.cells[index] ?? AttributedString())
                                .font(.subheadline)
                                .fontWeight(row.isHeader ? .semibold : .regular)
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
