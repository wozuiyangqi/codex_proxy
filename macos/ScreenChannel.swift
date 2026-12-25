// A private, inherited AF_UNIX socket pair. Neither end accepts new connections.
// Only the parent can produce a WindowTarget. The worker cannot specify a PID,
// a window id, a coordinate, a key combination or a program to run.
import Cocoa

private final class WindowWire: @unchecked Sendable {
  let parent: FileHandle
  let child: FileHandle
  let output = DispatchQueue(label: "local.gptbot.window.replies", qos: .userInitiated)
  init() throws {
    var fds = [Int32](repeating: -1, count: 2)
    guard socketpair(AF_UNIX, SOCK_STREAM, 0, &fds) == 0 else { throw WindowIssue("无法连接窗口服务") }
    for fd in fds {
      _ = fcntl(fd, F_SETFD, FD_CLOEXEC)
      var enabled: Int32 = 1
      setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &enabled, socklen_t(MemoryLayout<Int32>.size))
    }
    parent = FileHandle(fileDescriptor: fds[0], closeOnDealloc: true)
    child = FileHandle(fileDescriptor: fds[1], closeOnDealloc: true)
  }
  func listen(_ accept: @escaping @MainActor ([String: Any]?) -> Void) {
    DispatchQueue.global(qos: .userInitiated).async { [self] in
      defer { DispatchQueue.main.async { accept(nil) } }
      var input = Data()
      var buffer = [UInt8](repeating: 0, count: 8192)
      while true {
        // A command can be much shorter than a buffer. Read a single
        // socket fragment, without waiting to fill the whole buffer.
        let count = Darwin.read(parent.fileDescriptor, &buffer, 8192)
        if count < 0 && errno == EINTR { continue }
        guard count > 0 else { return }
        input.append(contentsOf: buffer.prefix(count))
        while let end = input.firstIndex(of: 10) {
          guard end - input.startIndex < 16384,
            let request = (try? JSONSerialization.jsonObject(with: input[..<end])) as? [String: Any]
          else { return }
          input.removeSubrange(...end)
          DispatchQueue.main.async { accept(request) }
        }
        if input.count > 16384 { return }
      }
    }
  }
  func send(_ json: [String: Any]) {
    output.async { [self] in
      guard var bytes = try? JSONSerialization.data(withJSONObject: json),
        bytes.count < 6 * 1024 * 1024
      else { return }
      bytes.append(10)
      try? parent.write(contentsOf: bytes)
    }
  }
}

struct WindowRequest {
  let lease: String
  let member: String
  let mode: String
  let seconds: Int
  init(_ data: [String: Any]) throws {
    guard let lease = data["lease"] as? String,
      lease.range(of: "^[0-9a-f]{32}$", options: .regularExpression) != nil,
      let name = data["member"] as? String, !name.isEmpty, name.count <= 32,
      name.rangeOfCharacter(from: .controlCharacters) == nil,
      let mode = data["mode"] as? String, ["read", "confirm", "auto"].contains(mode),
      let seconds = data["seconds"] as? Int, [0, 60, 180, 300].contains(seconds)
    else { throw WindowIssue("窗口授权信息无效") }
    self.lease = lease
    self.member = name
    self.mode = mode
    self.seconds = seconds
  }
  var duration: String { seconds == 0 ? "本轮任务结束" : "\(seconds/60) 分钟" }
  var modeName: String { mode == "read" ? "仅识别" : mode == "confirm" ? "逐次确认" : "自动操作" }
}

@MainActor
private final class WindowIndicator: NSObject {
  let panel: NSPanel
  let label = NSTextField(labelWithString: "")
  let stop: () -> Void
  init(stop: @escaping () -> Void) {
    self.stop = stop
    panel = NSPanel(
      contentRect: NSRect(x: 0, y: 0, width: 374, height: 48),
      styleMask: [.nonactivatingPanel, .borderless], backing: .buffered, defer: false)
    super.init()
    panel.isOpaque = false
    panel.backgroundColor = .clear
    panel.hasShadow = true
    panel.isReleasedWhenClosed = false
    panel.hidesOnDeactivate = false
    panel.level = .floating
    panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .ignoresCycle]
    panel.isMovableByWindowBackground = true
    let bg = NSVisualEffectView(frame: panel.contentView!.bounds)
    bg.material = .hudWindow
    bg.blendingMode = .behindWindow
    bg.state = .active
    bg.wantsLayer = true
    bg.layer?.cornerRadius = 15
    bg.layer?.masksToBounds = true
    label.frame = NSRect(x: 16, y: 14, width: 249, height: 19)
    label.font = .systemFont(ofSize: 13, weight: .medium)
    label.lineBreakMode = .byTruncatingMiddle
    let button = NSButton(title: "停止共享", target: self, action: #selector(hit))
    button.bezelStyle = .rounded
    button.hasDestructiveAction = true
    button.frame = NSRect(x: 266, y: 7, width: 100, height: 33)
    button.setAccessibilityLabel("停止共享窗口")
    bg.addSubview(label)
    bg.addSubview(button)
    panel.contentView = bg
    let screen = NSScreen.main?.visibleFrame ?? NSRect(x: 0, y: 0, width: 800, height: 600)
    panel.setFrameOrigin(NSPoint(x: screen.midX - 187, y: screen.maxY - 58))
    panel.orderFrontRegardless()
  }
  @objc private func hit() { stop() }
  func close() { panel.orderOut(nil) }
}

@MainActor
final class WindowChannel: NSObject {
  typealias Picker = @MainActor (WindowRequest) async throws -> (WindowTarget, String)
  private let wire: WindowWire
  private let choose: Picker
  private let dismiss: () -> Void
  private var request: WindowRequest?
  private var target: WindowTarget?
  private var name = ""
  private var active = false
  private var deadline: Date?
  private var indicator: WindowIndicator?
  private var timer: Timer?
  private var busyLease: String?
  private var lastPulse = Date.distantPast

  init(choose: @escaping Picker, dismiss: @escaping () -> Void) throws {
    self.choose = choose
    self.dismiss = dismiss
    self.wire = try WindowWire()
    super.init()
    let center = NSWorkspace.shared.notificationCenter
    for note in [
      NSWorkspace.willSleepNotification, NSWorkspace.screensDidSleepNotification,
      NSWorkspace.sessionDidResignActiveNotification, NSWorkspace.willPowerOffNotification,
    ] {
      center.addObserver(self, selector: #selector(screenLocked), name: note, object: nil)
    }
  }
  func prepare(_ process: Process) {
    process.standardInput = wire.child
    var env = process.environment ?? [:]
    env["GPTBOT_WINDOW_CHANNEL"] = "1"
    process.environment = env
  }
  func start() {
    try? wire.child.close()
    wire.listen { [weak self] packet in
      guard let self = self else { return }
      guard let packet = packet else {
        self.stop(notify: false)
        return
      }
      if packet["op"] as? String == "stop" {
        if let key = packet["lease"] as? String, key == self.request?.lease {
          self.stop(notify: false)
        }
        return
      }
      Task { @MainActor in await self.receive(packet) }
    }
  }
  @objc private func screenLocked() { stop() }
  func stop(notify: Bool = true) {
    guard let id = request?.lease else { return }
    target?.revoke()
    request = nil
    target = nil
    busyLease = nil
    active = false
    timer?.invalidate()
    timer = nil
    indicator?.close()
    indicator = nil
    deadline = nil
    dismiss()
    if notify { wire.send(["event": "stop", "lease": id]) }
  }
  private func refresh() {
    guard let request = request, let target = target else { return }
    let date = Date()
    if let limit = deadline, limit <= date {
      stop()
      return
    }
    if date.timeIntervalSince(lastPulse) > 1.0 {
      lastPulse = date
      if WindowTarget.info(target.windowID, pid: target.pid) == nil
        || (request.mode != "read" && target.pid != getpid() && !AXIsProcessTrusted())
      {
        stop()
        return
      }
    }
    let time =
      deadline.map { t -> String in
        let n = max(0, Int(ceil(t.timeIntervalSinceNow)))
        return String(format: "%d:%02d", n / 60, n % 60)
      } ?? "本轮"
    indicator?.label.stringValue =
      "● \(request.member) · \(name) · \(active ? request.modeName : "待发送") \(time)"
  }
  private func receive(_ data: [String: Any]) async {
    guard let seq = data["seq"] as? Int, seq > 0, let op = data["op"] as? String,
      let lease = data["lease"] as? String
    else { return }
    do {
      let result = try await handle(op, lease, data)
      guard request?.lease == lease else { throw WindowIssue("共享已停止") }
      wire.send(["seq": seq, "result": result])
    } catch {
      let reason = (error as? WindowIssue)?.message ?? "窗口服务未能完成本次请求"
      wire.send(["seq": seq, "error": reason])
      if op == "pick" && lease == request?.lease { stop(notify: false) }
    }
  }
  private func handle(_ op: String, _ id: String, _ data: [String: Any]) async throws -> [String:
    Any]
  {
    if op == "pick" {
      guard request == nil else { throw WindowIssue("已经选定窗口，请先停止当前共享") }
      let selection = try WindowRequest(data)
      request = selection
      WindowTarget.prepareRecognition()
      let (window, app) = try await choose(selection)
      guard request?.lease == id else {
        window.revoke()
        throw WindowIssue("已取消选择")
      }
      target = window
      name = app
      deadline = Date().addingTimeInterval(180)
      window.limit(deadline)
      indicator = WindowIndicator { [weak self] in self?.stop() }
      let timer = Timer(timeInterval: 0.5, repeats: true) { [weak self] _ in
        Task { @MainActor in self?.refresh() }
      }
      self.timer = timer
      RunLoop.main.add(timer, forMode: .common)
      refresh()
      return ["app": app]
    }
    guard let selection = request, selection.lease == id, let window = target, busyLease == nil,
      deadline.map({ $0 > Date() }) ?? true
    else { throw WindowIssue("窗口操作已失效") }
    if op == "begin" && !active {
      active = true
      deadline = selection.seconds == 0 ? nil : Date().addingTimeInterval(Double(selection.seconds))
      window.limit(deadline)
      refresh()
      return ["ok": true]
    }
    guard active else { throw WindowIssue("尚未发出本轮任务") }
    busyLease = id
    defer { if busyLease == id { busyLease = nil } }
    if op == "view" { return try await window.view() }
    guard op == "act", selection.mode != "read", let approved = data["approved"] as? Bool,
      selection.mode == "auto" || approved,
      let ref = data["ref"] as? Int, let kind = data["kind"] as? String,
      let value = data["value"] as? String
    else { throw WindowIssue("当前授权不允许此操作") }
    let ack = try await window.act(ref: ref, kind: kind, value: value, approved: approved)
    return ["ack": ack]
  }
}
