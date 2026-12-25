import AppKit
import UniformTypeIdentifiers
import WebKit

struct MeetingImportError: LocalizedError {
    let message: String
    var errorDescription: String? { message }
    init(_ value: String) { message = value }
}

// Outside the app, recordings are referenced only by the exact URLs provided by
// Finder, an open panel or a file promise. JS never supplies a path or gets one.
private struct Recording: Sendable {
    let id = UUID().uuidString
    let url: URL
    let temporary: URL?
    let size: Int
    let modified: Date
    let inode: UInt64
    static let extensions = ["m4a", "wav", "mp3"]
    static let limit = 1_073_741_824

    init(_ url: URL, temporary: URL? = nil) throws {
        guard url.isFileURL, Self.extensions.contains(url.pathExtension.lowercased()),
              !url.deletingPathExtension().lastPathComponent.isEmpty else {
            throw MeetingImportError("请选择 M4A、MP3 或 WAV 录音")
        }
        let attributes = try FileManager.default.attributesOfItem(atPath: url.path)
        guard attributes[.type] as? FileAttributeType == .typeRegular,
              let size = attributes[.size] as? Int,
              let modified = attributes[.modificationDate] as? Date,
              let inode = attributes[.systemFileNumber] as? UInt64 else {
            throw MeetingImportError("请直接选择录音文件，不能使用替身或文件夹")
        }
        guard size > 0 && size <= Self.limit else {
            throw MeetingImportError("录音不能为空，且单段最多 1 GiB")
        }
        guard url.deletingPathExtension().lastPathComponent.unicodeScalars.count <= 120 else {
            throw MeetingImportError("请将录音文件名缩短至 120 个字以内")
        }
        self.size = size
        self.modified = modified
        self.inode = inode
        self.url = url
        self.temporary = temporary
    }

    func copy(to dest: URL) throws {
        let current = try Recording(url)
        guard current.inode == inode && current.modified == modified && current.size == size else {
            throw MeetingImportError("文件已变化，请重新选择录音")
        }
        let fm = FileManager.default
        let root = dest.deletingLastPathComponent()
        try fm.createDirectory(at: root, withIntermediateDirectories: true,
                               attributes: [.posixPermissions: 0o700])
        guard try fm.attributesOfItem(atPath: root.path)[.type] as? FileAttributeType == .typeDirectory else {
            throw MeetingImportError("暂存目录无效")
        }
        do {
            try fm.copyItem(at: url, to: dest)
            let copy = try Recording(dest)
            guard copy.size == size else { throw MeetingImportError("文件未完全拷贝，请重试") }
            try fm.setAttributes([.posixPermissions: 0o600], ofItemAtPath: dest.path)
        } catch {
            try? fm.removeItem(at: dest)
            throw error
        }
    }
}

@MainActor final class MeetingInbox {
    private var selection: Recording?
    var pending: [String:Any]? {
        guard let item = selection else { return nil }
        return ["id": item.id, "name": item.url.lastPathComponent, "size": item.size]
    }

    func clear() {
        if let temp = selection?.temporary { try? FileManager.default.removeItem(at: temp) }
        selection = nil
    }

    func choose(_ url: URL, temporary: URL? = nil) throws {
        let incoming = try Recording(url, temporary: temporary)
        clear()
        selection = incoming
    }

    func stage(id: String, user: Int, room: Int, data: URL,
               valid: @MainActor () -> Bool = { true }) async throws -> String {
        guard let item = selection, item.id == id, user > 0, room > 0 else {
            throw MeetingImportError("所选录音已失效，请重新选择")
        }
        selection = nil
        defer {
            if let temp = item.temporary { try? FileManager.default.removeItem(at: temp) }
        }
        let token = UUID().uuidString.replacingOccurrences(of: "-", with: "").lowercased()
        let name = "\(user)-\(room)-\(token).\(item.url.pathExtension.lowercased())"
        let dest = data.appendingPathComponent("meeting-inbox", isDirectory: true)
            .appendingPathComponent(name)
        try await Task.detached(priority: .userInitiated) { try item.copy(to: dest) }.value
        guard valid() else {
            try? FileManager.default.removeItem(at: dest)
            throw MeetingImportError("登录已变更，请重新选择录音")
        }
        return token
    }
}

@MainActor final class MeetingHost: NSObject, WKScriptMessageHandlerWithReply {
    let inbox = MeetingInbox()
    weak var window: NSWindow?
    var dataRoot: URL?
    var allowed: (URL?) -> Bool = { _ in false }
    var notify: () -> Void = {}
    private var problem: String?
    private var account: Int?
    private var session = UUID()
    private var selection = UUID()

    @discardableResult
    func beginSelection() -> UUID {
        selection = UUID()
        return selection
    }

    func logout() {
        session = UUID()
        beginSelection()
        account = nil
        inbox.clear()
        problem = nil
    }

    func bind(user: Int) {
        // Cold Finder opens may arrive before the first local sign-in.
        if let previous = account, previous != user { logout() }
        account = user
    }

    func offer(_ urls: [URL], temporary: URL? = nil, request: UUID? = nil) {
        if let request, request != selection {
            if let temp = temporary { try? FileManager.default.removeItem(at: temp) }
            return
        }
        beginSelection()
        do {
            guard urls.count == 1, let url = urls.first else {
                throw MeetingImportError("请一次导入一段录音")
            }
            try inbox.choose(url, temporary: temporary)
            problem = nil
        } catch {
            if let temp = temporary { try? FileManager.default.removeItem(at: temp) }
            problem = (error as? MeetingImportError)?.message ?? "无法读取录音，请先存入访达再选择"
        }
        window?.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        notify()
    }

    func addMenuItems(to menu: NSMenu) {
        func add(_ title: String, _ action: Selector, _ key: String = "") {
            let item = menu.addItem(withTitle: title, action: action, keyEquivalent: key)
            item.target = self
            if key == "O" { item.keyEquivalentModifierMask = [.command, .shift] }
        }
        add("导入录音…", #selector(importAudio), "o")
        // AppKit matches the shifted character for ⌘⇧O. A lowercase key
        // plus the shift modifier can display a shortcut that never fires.
        add("从下载文件夹选择录音…", #selector(importDownloads), "O")
        add("打开语音备忘录", #selector(voiceMemos))
        menu.addItem(.separator())
        add("iPhone 录音与会议助手使用手册", #selector(meetingGuide))
    }

    @objc func importAudio() { panel(downloads: false) }
    @objc func importDownloads() { panel(downloads: true) }
    @objc func meetingGuide() {
        if let url = Bundle.main.url(forResource: "GPTBot-Meetings", withExtension: "pdf") {
            NSWorkspace.shared.open(url)
        }
    }

    func panel(downloads: Bool) {
        guard let window = window, window.attachedSheet == nil else { return }
        let p = NSOpenPanel()
        p.title = downloads ? "选择隔空投送的录音" : "导入会议录音"
        p.prompt = "选择录音"
        p.allowsMultipleSelection = false
        p.canChooseDirectories = false
        p.allowedContentTypes = Recording.extensions.compactMap { UTType(filenameExtension: $0) }
        if downloads {
            p.directoryURL = FileManager.default.urls(for: .downloadsDirectory, in: .userDomainMask).first
        }
        let request = beginSelection()
        p.beginSheetModal(for: window) { [weak self] result in
            if result == .OK { self?.offer(p.urls, request: request) }
        }
    }

    @objc func voiceMemos() {
        let workspace = NSWorkspace.shared
        guard let app = workspace.urlForApplication(withBundleIdentifier: "com.apple.VoiceMemos") else {
            problem = "未找到语音备忘录，请从访达选择录音"
            notify()
            return
        }
        workspace.openApplication(at: app, configuration: NSWorkspace.OpenConfiguration())
    }

    func userContentController(_ userContentController: WKUserContentController,
                               didReceive message: WKScriptMessage,
                               replyHandler reply: @escaping (Any?, String?) -> Void) {
        guard message.frameInfo.isMainFrame, allowed(message.frameInfo.request.url),
              let body = message.body as? [String:Any], let action = body["action"] as? String else {
            reply(nil, "仅允许在 GPTBot 内导入录音")
            return
        }
        switch action {
        case "pending":
            guard let user = body["user"] as? Int, user > 0 else {
                reply(nil, "请先登录")
                return
            }
            bind(user: user)
            if let error = problem {
                problem = nil
                reply(nil, error)
            } else {
                reply(inbox.pending, nil)
            }
        case "discard":
            if let id = body["id"] as? String, id == (inbox.pending?["id"] as? String) {
                inbox.clear()
            }
            reply(true, nil)
        case "supersede":
            if let user = body["user"] as? Int, user == account {
                beginSelection()
                inbox.clear()
                problem = nil
            }
            reply(true, nil)
        case "logout":
            if account == nil || (body["user"] as? Int) == account { logout() }
            reply(true, nil)
        case "choose", "downloads":
            panel(downloads: action == "downloads")
            reply(true, nil)
        case "memos":
            voiceMemos()
            reply(true, nil)
        case "stage":
            guard let id = body["id"] as? String, let user = body["user"] as? Int,
                  let room = body["room"] as? Int, user == account, let root = dataRoot else {
                reply(nil, "请先登录并选择群聊")
                return
            }
            let current = session
            Task { @MainActor in
                do {
                    let token = try await inbox.stage(id: id, user: user, room: room, data: root,
                                                      valid: { self.session == current })
                    reply(token, nil)
                }
                catch { reply(nil, (error as? MeetingImportError)?.message ?? "无法导入录音，请重新选择") }
            }
        default:
            reply(nil, "未知的录音操作")
        }
    }
}


// Voice Memos and other Mac apps can promise a file instead of supplying a URL.
// Keep ordinary file/folder/image drops in WebKit for the existing attachment UI.
@MainActor final class MeetingWebView: WKWebView {
    weak var meetingHost: MeetingHost?

    func enableRecordingDrops(_ host: MeetingHost) {
        meetingHost = host
        let extra = NSFilePromiseReceiver.readableDraggedTypes.map { NSPasteboard.PasteboardType($0) }
        registerForDraggedTypes(registeredDraggedTypes + extra)
    }

    private func promise(_ sender: NSDraggingInfo) -> NSFilePromiseReceiver? {
        let pb = sender.draggingPasteboard
        guard let host = meetingHost, host.allowed(url),
              pb.availableType(from: [.fileURL]) == nil,
              let list = pb.readObjects(forClasses: [NSFilePromiseReceiver.self]) as? [NSFilePromiseReceiver],
              list.count == 1, let receiver = list.first,
              receiver.fileTypes.count == 1, let type = receiver.fileTypes.first,
              UTType(type)?.conforms(to: .audio) == true else { return nil }
        return receiver
    }

    override func draggingEntered(_ sender: NSDraggingInfo) -> NSDragOperation {
        if promise(sender) != nil { return .copy }
        return super.draggingEntered(sender)
    }

    override func draggingUpdated(_ sender: NSDraggingInfo) -> NSDragOperation {
        if promise(sender) != nil { return .copy }
        return super.draggingUpdated(sender)
    }

    override func prepareForDragOperation(_ sender: NSDraggingInfo) -> Bool {
        if promise(sender) != nil { return true }
        return super.prepareForDragOperation(sender)
    }

    override func performDragOperation(_ sender: NSDraggingInfo) -> Bool {
        guard let receiver = promise(sender), let host = meetingHost else {
            return super.performDragOperation(sender)
        }
        let temp = FileManager.default.temporaryDirectory
            .appendingPathComponent("gptbot-import-\(UUID().uuidString)", isDirectory: true)
        do {
            try FileManager.default.createDirectory(at: temp, withIntermediateDirectories: false,
                                                    attributes: [.posixPermissions: 0o700])
        } catch { return false }
        let request = host.beginSelection()
        receiver.receivePromisedFiles(atDestination: temp, options: [:], operationQueue: .main) {
            url, error in
            let valid = error == nil && url.deletingLastPathComponent().resolvingSymlinksInPath().path ==
                temp.resolvingSymlinksInPath().path
            Task { @MainActor in host.offer(valid ? [url] : [], temporary: temp, request: request) }
        }
        return true
    }
}
