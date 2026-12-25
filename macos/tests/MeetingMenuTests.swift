import AppKit

// Exercise AppKit's keyboard matching without opening a picker or reading the
// Downloads folder. The event is delivered to this process's private menu only.
@main @MainActor final class MeetingMenuTests: NSObject {
    private var routes = [String]()
    @objc func importAudio() { routes.append("file") }
    @objc func importDownloads() { routes.append("downloads") }

    static func main() {
        let app = NSApplication.shared
        app.setActivationPolicy(.accessory)
        let bar = NSMenu()
        let item = bar.addItem(withTitle: "会议", action: nil, keyEquivalent: "")
        let menu = NSMenu(title: item.title)
        bar.setSubmenu(menu, for: item)
        let host = MeetingHost()
        host.addMenuItems(to: menu)
        app.mainMenu = bar
        let probe = MeetingMenuTests()
        let expected: [(String, Selector)] = [
            ("导入录音…", #selector(MeetingHost.importAudio)),
            ("从下载文件夹选择录音…", #selector(MeetingHost.importDownloads)),
            ("打开语音备忘录", #selector(MeetingHost.voiceMemos)),
            ("iPhone 录音与会议助手使用手册", #selector(MeetingHost.meetingGuide)),
        ]
        for (index, command) in expected.enumerated() {
            guard let entry = menu.item(withTitle: command.0), entry.action == command.1,
                  entry.target === host else { fatalError("Missing command \(command.0)") }
            if index < 2 { entry.target = probe }
        }
        for shift in [false, true] {
            let flags: NSEvent.ModifierFlags = shift ? [.command, .shift] : [.command]
            let key = shift ? "O" : "o"
            let event = NSEvent.keyEvent(with: .keyDown, location: .zero, modifierFlags: flags,
                timestamp: ProcessInfo.processInfo.systemUptime, windowNumber: 0, context: nil,
                characters: key, charactersIgnoringModifiers: key, isARepeat: false, keyCode: 31)!
            precondition(menu.performKeyEquivalent(with: event), "Missing shortcut \(key)")
        }
        precondition(probe.routes == ["file", "downloads"])
        print("PASS · ⌘O, ⇧⌘O, Voice Memos and meeting guide menu routes")
    }
}
