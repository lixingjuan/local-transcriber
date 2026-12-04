import Foundation

@main
struct CloudTranslationsCheck {
    static func main() throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: root) }
        let mac = "00000000-0000-4000-8000-000000000001"
        let phone = UUID(uuidString: "00000000-0000-4000-8000-000000000002")!
        let tablet = UUID(uuidString: "00000000-0000-4000-8000-000000000003")!
        let version = CloudTranslations.fingerprint(Data("test transcript".utf8))
        let shared = CloudTranslations.directory(in: root, fingerprint: version)
        try FileManager.default.createDirectory(at: shared, withIntermediateDirectories: true)
        let incoming = try JSONEncoder().encode(["0": "Mac 译文", "9": "无效段落"])
        try incoming.write(to: shared.appendingPathComponent(mac + ".zh-Hans.json"))

        let first = try CloudTranslations.synchronize(
            folder: root, fingerprint: version, deviceID: phone, local: [1: "手机旧译文"], segmentCount: 3
        )
        precondition(first == [0: "Mac 译文", 1: "手机旧译文"])
        let second = try CloudTranslations.synchronize(
            folder: root, fingerprint: version, deviceID: tablet, local: [0: "重复译文", 2: "iPad 译文"], segmentCount: 3
        )
        precondition(second == [0: "Mac 译文", 1: "手机旧译文", 2: "iPad 译文"])
        let refreshed = try CloudTranslations.synchronize(
            folder: root, fingerprint: version, deviceID: phone, local: [1: "手机旧译文"], segmentCount: 3
        )
        precondition(refreshed == second)
        let updated = try CloudTranslations.synchronize(
            folder: root, fingerprint: CloudTranslations.fingerprint(Data("new revision".utf8)),
            deviceID: phone, local: [:], segmentCount: 3
        )
        precondition(updated.isEmpty)
        print("Cloud translation checks passed.")
    }
}
