import Foundation

@main struct MeetingImportTests {
    @MainActor static func main() async throws {
        let fm = FileManager.default
        let root = fm.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try fm.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? fm.removeItem(at: root) }
        let source = root.appendingPathComponent("开会 📝.M4A")
        let data = Data([0, 0, 0, 24]) + Data("ftypM4Arecording".utf8)
        try data.write(to: source)
        let inbox = MeetingInbox()
        try inbox.choose(source)
        guard let meta = inbox.pending, let key = meta["id"] as? String else { fatalError() }
        precondition(meta["name"] as? String == source.lastPathComponent)
        precondition(!String(describing: meta).contains(root.path))
        do {
            _ = try await inbox.stage(id: "../../etc", user: 1, room: 9, data: root)
            fatalError("arbitrary path accepted")
        } catch {}
        let token = try await inbox.stage(id: key, user: 1, room: 9, data: root)
        precondition(token.count == 32 && token.allSatisfy(\.isHexDigit))
        let copy = root.appendingPathComponent("meeting-inbox/1-9-\(token).m4a")
        let saved = try Data(contentsOf: copy)
        precondition(saved == data && inbox.pending == nil)
        do {
            _ = try await inbox.stage(id: key, user: 1, room: 9, data: root)
            fatalError("ticket replay")
        } catch {}
        try inbox.choose(source)
        let id = inbox.pending!["id"] as! String
        try Data("changed".utf8).write(to: source)
        do {
            _ = try await inbox.stage(id: id, user: 1, room: 9, data: root)
            fatalError("file changed")
        } catch {}
        let alias = root.appendingPathComponent("alias.m4a")
        try fm.createSymbolicLink(at: alias, withDestinationURL: source)
        do { try inbox.choose(alias); fatalError("symlink") } catch {}
        do { try inbox.choose(root.appendingPathComponent("bad.py")); fatalError("extension") } catch {}
        inbox.clear()
        precondition(fm.fileExists(atPath: source.path))
        let host = MeetingHost()
        func pendingCopy(_ label: String) throws -> URL {
            let folder = root.appendingPathComponent(label, isDirectory: true)
            try fm.createDirectory(at: folder, withIntermediateDirectories: false)
            let copy = folder.appendingPathComponent("语音备忘录.m4a")
            try data.write(to: copy)
            return copy
        }
        host.bind(user: 1)
        let first = host.beginSelection()
        let pending = try pendingCopy("promise")
        host.logout()
        host.bind(user: 2)
        host.offer([pending], temporary: pending.deletingLastPathComponent(), request: first)
        precondition(host.inbox.pending == nil)
        precondition(!fm.fileExists(atPath: pending.path))
        let older = host.beginSelection()
        let olderURL = try pendingCopy("earlier")
        _ = host.beginSelection()
        try host.inbox.choose(source)
        host.offer([olderURL], temporary: olderURL.deletingLastPathComponent(), request: older)
        precondition(!fm.fileExists(atPath: olderURL.path))
        precondition(host.inbox.pending?["name"] as? String == source.lastPathComponent)
        host.bind(user: 3)
        precondition(host.inbox.pending == nil)
        host.logout()
        try host.inbox.choose(source)
        host.bind(user: 4)
        precondition(host.inbox.pending?["name"] as? String == source.lastPathComponent)
        let stagedID = host.inbox.pending!["id"] as! String
        do {
            _ = try await host.inbox.stage(id: stagedID, user: 4, room: 8, data: root, valid: { false })
            fatalError("staged after user signed out")
        } catch {}
        let files = try fm.contentsOfDirectory(atPath: root.appendingPathComponent("meeting-inbox").path)
        precondition(!files.contains { $0.hasPrefix("4-8-") })
        host.logout()
        print("PASS · late promise across logout, replaced selection, cold login")
        print("PASS · selected recording, one-use handoff, changed file, symlink, no file paths")
    }
}
