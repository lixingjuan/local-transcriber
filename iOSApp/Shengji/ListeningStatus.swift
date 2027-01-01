import Foundation

enum ListeningStatus: String, Codable, CaseIterable {
    case unmarked
    case review
    case mastered

    var title: String {
        switch self {
        case .unmarked: "未标记"
        case .review: "待复习"
        case .mastered: "已掌握"
        }
    }
}

struct ListeningStatusEntry: Codable, Equatable {
    let version: Int
    let status: ListeningStatus
    let updatedAt: Int64
    let device: String

    init(status: ListeningStatus, device: UUID, previous: Self?) {
        self.version = 1
        self.status = status
        self.updatedAt = max(Int64(Date().timeIntervalSince1970 * 1_000), (previous?.updatedAt ?? 0) + 1)
        self.device = device.uuidString.lowercased()
    }

    var isValid: Bool {
        version == 1 && updatedAt > 0 && updatedAt < (1 << 53)
            && UUID(uuidString: device)?.uuidString.lowercased() == device
    }

    func isNewer(than other: Self?) -> Bool {
        guard let other else { return true }
        return (updatedAt, device) > (other.updatedAt, other.device)
    }
}

actor CloudListeningStatus {
    static let shared = CloudListeningStatus()

    #if os(iOS)
    func synchronize(bookmark: Data, folders: [String: String], device: UUID,
                     local: [String: ListeningStatusEntry]) throws -> [String: ListeningStatusEntry] {
        var stale = false
        let root = try URL(resolvingBookmarkData: bookmark, options: .withoutUI,
                           relativeTo: nil, bookmarkDataIsStale: &stale)
        guard root.startAccessingSecurityScopedResource() else { throw CocoaError(.fileReadNoPermission) }
        defer { root.stopAccessingSecurityScopedResource() }

        var incoming: [String: ListeningStatusEntry] = [:]
        for (key, path) in folders {
            try Task.checkCancellation()
            do {
                incoming[key] = try Self.synchronize(
                    folder: root.appendingPathComponent(path, isDirectory: true), device: device, local: local[key]
                )
            } catch {
                NSLog("Learning status sync failed for %@: %@", path, error.localizedDescription)
            }
        }
        return incoming
    }
    #endif

    // Shared with listening_status.py. Each device owns one file in the recording package.
    static func synchronize(folder: URL, device: UUID, local: ListeningStatusEntry?) throws -> ListeningStatusEntry? {
        let directory = folder.appendingPathComponent("学习状态", isDirectory: true)
        let files = FileManager.default
        let deviceName = device.uuidString.lowercased()
        let ownFile = directory.appendingPathComponent(deviceName).appendingPathExtension("json")
        let urls: [URL]
        if files.fileExists(atPath: directory.path) {
            urls = try files.contentsOfDirectory(at: directory, includingPropertiesForKeys: [.ubiquitousItemDownloadingStatusKey])
        } else {
            urls = []
        }

        var winner = local
        var own: ListeningStatusEntry?
        for url in urls where url.pathExtension == "json" {
            let name = url.deletingPathExtension().lastPathComponent
            guard UUID(uuidString: name)?.uuidString.lowercased() == name else { continue }
            do {
                if try url.resourceValues(forKeys: [.ubiquitousItemDownloadingStatusKey])
                    .ubiquitousItemDownloadingStatus == .notDownloaded {
                    try files.startDownloadingUbiquitousItem(at: url)
                    if name == deviceName { throw CocoaError(.fileReadNoSuchFile) }
                    continue
                }
                let entry = try JSONDecoder().decode(ListeningStatusEntry.self, from: CloudTranslations.readData(url))
                guard entry.isValid, entry.device == name else { throw CocoaError(.fileReadCorruptFile) }
                if name == deviceName { own = entry }
                if entry.isNewer(than: winner) { winner = entry }
            } catch {
                if name == deviceName { throw error }
            }
        }
        // Keep resets as entries so an older value from another device cannot restore a status.
        if let winner, winner.device == deviceName, winner != own {
            if !files.fileExists(atPath: directory.path) {
                try files.createDirectory(at: directory, withIntermediateDirectories: false)
            }
            try CloudTranslations.writeData(JSONEncoder().encode(winner), to: ownFile)
        }
        return winner
    }
}
