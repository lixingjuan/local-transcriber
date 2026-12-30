import Foundation

struct MarkPart: Codable, Hashable {
    enum Kind: String, Codable { case original, translation }
    let time: Int
    let type: Kind
    let start: Int
    let text: String

    func range(in source: String) -> NSRange? {
        let range = NSRange(location: start, length: text.utf16.count)
        guard start >= 0, start <= source.utf16.count - range.length,
              (source as NSString).substring(with: range) == text else { return nil }
        return range
    }

    func contains(_ other: Self) -> Bool {
        type == other.type && time == other.time && start <= other.start &&
        other.start - start <= text.utf16.count - other.text.utf16.count &&
        (text as NSString).substring(with: NSRange(location: other.start - start,
                                                   length: other.text.utf16.count)) == other.text
    }
}

// One immutable ID per addition. Removing a selection retires all observed copies,
// so stale device snapshots cannot restore it. A later re-add gets a fresh ID.
struct TranscriptMarks: Codable, Equatable {
    var version = 1
    var marks: [String: [MarkPart]] = [:]
    var deleted: Set<String> = []

    var visible: [[MarkPart]] {
        Set(marks.values).sorted {
            let a = $0[0], b = $1[0]
            return (a.time, a.type.rawValue, a.start, a.text) < (b.time, b.type.rawValue, b.start, b.text)
        }
    }

    mutating func merge(_ incoming: Self) {
        deleted.formUnion(incoming.deleted)
        marks.merge(incoming.marks) { old, _ in old }
        marks = marks.filter { !deleted.contains($0.key) }
    }

    mutating func remove(_ parts: [MarkPart]) {
        for (id, value) in marks where value == parts {
            deleted.insert(id)
            marks.removeValue(forKey: id)
        }
    }

    mutating func add(_ part: MarkPart) {
        guard !marks.values.contains(where: { $0.contains(where: { $0.contains(part) }) }) else { return }
        for parts in visible where parts.allSatisfy(part.contains) { remove(parts) }
        marks[UUID().uuidString.lowercased()] = [part]
    }

    static func decode(_ data: Data) throws -> Self {
        let value = try JSONDecoder().decode(Self.self, from: data)
        guard value.version == 1, value.marks.values.allSatisfy({ parts in
            !parts.isEmpty && parts.allSatisfy {
                $0.start >= 0 && $0.start < (1 << 53) && $0.time >= 0 && $0.time < (1 << 53) && !$0.text.isEmpty
            }
        }) else { throw CocoaError(.fileReadCorruptFile) }
        return value
    }

    private static let lock = NSLock()

    func readingSharedMarks(folder: URL, fingerprint: String) throws -> Self {
        let directory = Self.directory(in: folder, fingerprint: fingerprint)
        guard FileManager.default.fileExists(atPath: directory.path) else { return self }
        return try mergingSnapshots(in: directory).merged
    }

    private static func directory(in folder: URL, fingerprint: String) -> URL {
        folder.appendingPathComponent("标记", isDirectory: true)
            .appendingPathComponent(fingerprint, isDirectory: true)
    }

    func synchronize(folder: URL, fingerprint: String, device: UUID) throws -> Self {
        Self.lock.lock()
        defer { Self.lock.unlock() }
        let directory = Self.directory(in: folder, fingerprint: fingerprint)
        let manager = FileManager.default
        if !manager.fileExists(atPath: directory.path) {
            guard !marks.isEmpty || !deleted.isEmpty else { return self }
            guard manager.fileExists(atPath: folder.path) else { throw CocoaError(.fileNoSuchFile) }
            try manager.createDirectory(at: directory, withIntermediateDirectories: true)
        }
        let own = directory.appendingPathComponent(device.uuidString.lowercased() + ".json")
        let (merged, previous) = try mergingSnapshots(in: directory, device: device)
        if merged != previous && (!merged.marks.isEmpty || !merged.deleted.isEmpty) {
            try CloudTranslations.writeData(JSONEncoder().encode(merged), to: own)
        }
        return merged
    }

    private func mergingSnapshots(in directory: URL, device: UUID? = nil) throws -> (merged: Self, previous: Self?) {
        var merged = self
        var previous: Self?
        for url in try FileManager.default.contentsOfDirectory(at: directory, includingPropertiesForKeys: nil) {
            guard url.pathExtension == "json",
                  let id = UUID(uuidString: url.deletingPathExtension().lastPathComponent) else { continue }
            do {
                let state = try Self.decode(CloudTranslations.readData(url))
                if id == device { previous = state }
                merged.merge(state)
            } catch {
                NSLog("Reading mark snapshot failed: %@", String(describing: error))
                if id == device { throw error }
            }
        }
        return (merged, previous)
    }
}
