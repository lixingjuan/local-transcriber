import CryptoKit
import Foundation

enum CloudTranslations {
    // Wire format shared with mac_translation.py:
    // 译文/<SHA-256 of the cloud transcript JSON>/<device UUID>.zh-Hans.json
    // Each file maps zero-based segment indices to non-empty translated strings.
    private static let lock = NSLock()
    private static let suffix = ".zh-Hans.json"

    static func fingerprint(_ data: Data) -> String {
        SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
    }

    static func directory(in folder: URL, fingerprint: String) -> URL {
        folder.appendingPathComponent("译文", isDirectory: true).appendingPathComponent(fingerprint, isDirectory: true)
    }

    static func synchronize(
        folder: URL, fingerprint: String, deviceID: UUID, local: [Int: String], segmentCount: Int
    ) throws -> [Int: String] {
        lock.lock()
        defer { lock.unlock() }

        let directory = directory(in: folder, fingerprint: fingerprint)
        let manager = FileManager.default
        let local = validated(local, segmentCount: segmentCount)
        if !manager.fileExists(atPath: directory.path) {
            guard !local.isEmpty else { return [:] }
            guard manager.fileExists(atPath: folder.path) else { throw CocoaError(.fileNoSuchFile) }
            try manager.createDirectory(at: directory, withIntermediateDirectories: true)
        }
        let ownFile = directory.appendingPathComponent(deviceID.uuidString.lowercased() + suffix)
        var entries: [Int: String] = [:]
        var own: [Int: String] = [:]
        for url in try manager.contentsOfDirectory(at: directory, includingPropertiesForKeys: nil)
            .sorted(by: { $0.lastPathComponent < $1.lastPathComponent }) {
            let name = url.lastPathComponent
            guard name.hasSuffix(suffix), UUID(uuidString: String(name.dropLast(suffix.count))) != nil else { continue }
            if url == ownFile {
                own = try read(url, segmentCount: segmentCount)
                entries.merge(own) { first, _ in first }
            } else if let remote = try? read(url, segmentCount: segmentCount) {
                entries.merge(remote) { first, _ in first }
            }
        }

        // Upload only segments missing from iCloud. Separate device files avoid shared-file conflicts.
        let missing = local.filter { entries[$0.key] == nil }
        if !missing.isEmpty {
            own.merge(missing) { first, _ in first }
            let data = try JSONEncoder().encode(own)
            try writeData(data, to: ownFile)
            entries.merge(missing) { first, _ in first }
        }
        return entries
    }

    static func validated(_ entries: [Int: String], segmentCount: Int) -> [Int: String] {
        entries.filter { $0.key >= 0 && $0.key < segmentCount && !$0.value.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }
    }

    private static func read(_ url: URL, segmentCount: Int) throws -> [Int: String] {
        let data = try readData(url)
        let decoded = try JSONDecoder().decode([String: String].self, from: data)
        var entries: [Int: String] = [:]
        for (key, value) in decoded {
            if let index = Int(key), String(index) == key { entries[index] = value }
        }
        return validated(entries, segmentCount: segmentCount)
    }

    static func readData(_ url: URL) throws -> Data {
        var coordinationError: NSError?
        var result: Result<Data, Error>?
        NSFileCoordinator().coordinate(readingItemAt: url, options: [], error: &coordinationError) { file in
            result = Result { try Data(contentsOf: file) }
        }
        if let error = coordinationError { throw error }
        guard let data = try result?.get() else { throw CocoaError(.fileReadUnknown) }
        return data
    }

    static func writeData(_ data: Data, to ownFile: URL) throws {
        var coordinationError: NSError?
        var writeError: Error?
        NSFileCoordinator().coordinate(writingItemAt: ownFile, options: .forReplacing, error: &coordinationError) { url in
            do { try data.write(to: url, options: .atomic) }
            catch { writeError = error }
        }
        if let error = coordinationError ?? writeError { throw error }
    }
}
