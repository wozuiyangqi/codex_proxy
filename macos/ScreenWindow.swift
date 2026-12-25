// A window capability is created from a user-picked SCWindow only. There are no
// system-wide mouse events, keyboard events, clipboard operations or raw coordinates.
import ApplicationServices
import Cocoa
import CoreText
import ScreenCaptureKit
import Vision

struct WindowIssue: Error {
  let message: String
  init(_ message: String) { self.message = message }
}

private final class WindowLifetime: @unchecked Sendable {
  private let lock = NSLock()
  private var live = true
  private var deadline: Date?
  func end() { lock.withLock { live = false } }
  func limit(_ date: Date?) { lock.withLock { deadline = date } }
  func check() throws {
    guard lock.withLock({ live && (deadline == nil || deadline! > Date()) }) else {
      throw WindowIssue("共享窗口已停止或过期")
    }
  }
}

enum WindowPolicy {
  static let excluded = [
    "local.codexswarm.chat", "com.apple.systempreferences", "com.apple.SecurityAgent",
    "com.apple.ScreenSharing", "com.apple.systemuiserver", "com.apple.controlcenter",
    "com.apple.keychainaccess", "com.apple.Passwords", "com.apple.loginwindow",
    "com.apple.terminal", "com.googlecode.iterm2", "com.apple.ScriptEditor2",
    "com.apple.Automator", "com.apple.shortcuts", "com.apple.finder", "com.apple.dock",
    "com.openai.codex", "com.apple.ActivityMonitor", "com.apple.installer",
  ]
  static func blocked(bundle: String, title: String) -> Bool {
    let id = bundle.lowercased()
    return excluded.contains(where: { $0.lowercased() == id })
      || id.range(
        of:
          #"password|bitwarden|keychain|keepass|terminal|iterm|alacritty|wezterm|ghostty|warp-stable|securityagent|authenticator|screen\.sharing|remotedesktop|com\.apple\.system|com\.apple\.login|com\.apple\.preferences|com\.microsoft\.vscode|com\.jetbrains\.|com\.apple\.dt\.xcode|com\.todesktop\.230313mzl4w4u92"#,
        options: .regularExpression) != nil
      || title.range(
        of: #"(?i)终端|密码|钥匙串|系统设置|password|keychain|terminal|sign in|登录|验证码|解锁|安全性与隐私"#,
        options: .regularExpression) != nil
  }
  static func secret(_ text: String) -> Bool {
    text.range(
      of:
        #"(?i)密\s*码|验\s*证\s*码|授权码|恢复密钥|动态口令|password|passcode|one.time.code|verification.code|private.key|recovery.key|client.secret|api[ _-]?key|sk-[a-zA-Z0-9_-]{16,}"#,
      options: .regularExpression) != nil
  }
  static func blockedControl(_ label: String) -> Bool {
    secret(label)
      || label.range(
        of:
          #"(?i)删除|移除|废纸篓|回收站|销毁|销户|注销|退出|终止|清除|清空|抹掉|付款|支付|购买|下单|转账|充值|交易|提现|订阅|退订|续订|续费|转发|发送|上传|发布|共享|授权|允许|解锁|密码|注册|登录|安装|执行|提交|重置|导入|授予|delete|remove|erase|trash|discard|destroy|quit|install|execute|allow|unlock|authorize|submit|share|login|sign.in|log.in|password|pay\b|payment|checkout|purchase|buy\b|transfer|subscribe|upload|publish|send\b|token|reset"#,
        options: .regularExpression) != nil
  }
  static func needsApproval(_ label: String) -> Bool {
    label.range(
      of:
        #"(?i)确认|确定|完成|保存|存储|另存|应用|退出|更改|修改|替换|覆盖|创建|添加|连接|同步|导出|下载|继续|同意|启用|停用|取消|撤销|放弃|关闭|运行|开始|执行|启动|打开|前往|搜索|confirm|\bok\b|apply|save|accept|create|add\b|connect|sync|export|download|continue|enable|disable|run\b|open|search|start|cancel|undo|replace|close|done"#,
      options: .regularExpression) != nil
  }
}

private func attribute(_ element: AXUIElement, _ name: String) -> CFTypeRef? {
  var value: CFTypeRef?
  guard AXUIElementCopyAttributeValue(element, name as CFString, &value) == .success else {
    return nil
  }
  return value
}
private func axElement(_ v: CFTypeRef?) -> AXUIElement? {
  guard let v = v, CFGetTypeID(v) == AXUIElementGetTypeID() else { return nil }
  return (v as! AXUIElement)
}
private func axString(_ element: AXUIElement, _ name: String) -> String {
  (attribute(element, name) as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
}
private func axFrame(_ element: AXUIElement) -> CGRect? {
  var point = CGPoint.zero
  var size = CGSize.zero
  guard let p = attribute(element, kAXPositionAttribute), CFGetTypeID(p) == AXValueGetTypeID(),
    let s = attribute(element, kAXSizeAttribute), CFGetTypeID(s) == AXValueGetTypeID(),
    AXValueGetValue(p as! AXValue, .cgPoint, &point),
    AXValueGetValue(s as! AXValue, .cgSize, &size)
  else { return nil }
  let rect = CGRect(origin: point, size: size)
  return rect.isEmpty || rect.isInfinite || !point.x.isFinite || !point.y.isFinite ? nil : rect
}

extension CGRect {
  fileprivate func near(_ b: CGRect) -> Bool {
    abs(minX - b.minX) < 2 && abs(minY - b.minY) < 2 && abs(width - b.width) < 2
      && abs(height - b.height) < 2
  }
}

private struct Control {
  let element: AXUIElement
  let kind: String
  let role: String
  let label: String
  let frame: CGRect
  let previous: String?
  let number: Double?
  let confirm: Bool
  func same(as old: Control) -> Bool {
    CFEqual(element, old.element) && role == old.role && kind == old.kind && label == old.label
      && frame.near(old.frame) && previous == old.previous && number == old.number
      && confirm == old.confirm
  }
}

actor WindowTarget {
  nonisolated private let lifetime = WindowLifetime()
  nonisolated let windowID: CGWindowID
  nonisolated let pid: pid_t
  private let application: NSRunningApplication
  private let appAX: AXUIElement
  private let filter: SCContentFilter
  private let control: Bool
  private var savedWindow: AXUIElement?
  private var controls = [Int: Control]()
  private var sequence = 0
  private var previewDate = Date.distantPast
  private var previewFrame = CGRect.zero
  private var previewTitle = ""
  private var previewDocument = [String]()
  private var generation = 0

  init(window: SCWindow, filter: SCContentFilter, control: Bool) throws {
    guard let owner = window.owningApplication,
      let app = NSRunningApplication(processIdentifier: owner.processID),
      filter.style == .window, window.windowLayer == 0,
      !WindowPolicy.blocked(bundle: owner.bundleIdentifier, title: window.title ?? "")
    else {
      throw WindowIssue("请选择一个普通应用窗口。此窗口涉及系统权限、命令、账号或隐私，不能共享。")
    }
    if #available(macOS 15.2, *) {
      guard filter.includedWindows.count == 1,
        filter.includedWindows.first?.windowID == window.windowID
      else {
        throw WindowIssue("窗口范围不明确，请只选择一个窗口")
      }
    }
    self.application = app
    self.appAX = AXUIElementCreateApplication(owner.processID)
    self.pid = owner.processID
    self.filter = filter
    self.control = control
    self.windowID = window.windowID
    AXUIElementSetMessagingTimeout(appAX, 1.0)
  }
  nonisolated func revoke() { lifetime.end() }
  nonisolated func limit(_ date: Date?) { lifetime.limit(date) }

  // CGWindowID is tied to the original running process. Match the accessibility
  // window by bounds and retain the very same AX object across captures.
  nonisolated static func info(_ id: CGWindowID, pid: pid_t) -> (CGRect, String)? {
    guard let rows = CGWindowListCopyWindowInfo(.optionIncludingWindow, id) as? [[String: Any]],
      rows.count == 1, let row = rows.first,
      row[kCGWindowOwnerPID as String] as? Int32 == pid,
      row[kCGWindowNumber as String] as? CGWindowID == id,
      row[kCGWindowIsOnscreen as String] as? Bool == true,
      row[kCGWindowLayer as String] as? Int == 0,
      let bounds = row[kCGWindowBounds as String] as? [String: Any],
      let frame = CGRect(dictionaryRepresentation: bounds as CFDictionary),
      frame.width >= 60, frame.height >= 44, frame.width < 32000, frame.height < 32000
    else { return nil }
    return (frame, row[kCGWindowName as String] as? String ?? "")
  }
  private func identity() throws -> (CGRect, String) {
    try lifetime.check()
    guard !application.isTerminated, let (frame, title) = Self.info(windowID, pid: pid),
      !WindowPolicy.blocked(bundle: application.bundleIdentifier ?? "", title: title)
    else { throw WindowIssue("选定窗口已关闭、最小化或不再适合共享") }
    return (frame, title)
  }
  private func resolve(_ frame: CGRect) throws -> AXUIElement? {
    guard pid == getpid() || AXIsProcessTrusted() else {
      if !control { return nil }
      throw WindowIssue("GPTBot 尚无辅助功能权限，请由你本人在系统设置中开启")
    }
    guard (attribute(appAX, kAXHiddenAttribute) as? Bool) != true else {
      throw WindowIssue("选中的应用已隐藏")
    }
    let windows = (attribute(appAX, kAXWindowsAttribute) as? [AXUIElement] ?? []).filter {
      element in
      axFrame(element)?.near(frame) == true
        && (attribute(element, kAXMinimizedAttribute) as? Bool != true)
    }
    guard windows.count == 1, let window = windows.first else {
      if !control { return nil }
      throw WindowIssue("无法唯一匹配这个窗口，请移开同应用的重叠窗口，或改用仅识别")
    }
    if let prior = savedWindow, !CFEqual(prior, window) { throw WindowIssue("目标窗口已更换，请重新共享") }
    if attribute(window, kAXModalAttribute) as? Bool == true {
      throw WindowIssue("不能共享系统或应用的模态对话框")
    }
    if WindowPolicy.blocked(bundle: "", title: axString(window, kAXTitleAttribute)) {
      throw WindowIssue("当前窗口涉及隐私，已暂停读取")
    }
    savedWindow = window
    return window
  }

  // CGWindow may withhold the title for a window chosen in the system picker.
  // Use the AX title/document as a second local check, never send them as metadata.
  private func document() -> [String] {
    guard let window = savedWindow else { return [] }
    return [axString(window, kAXTitleAttribute), axString(window, kAXDocumentAttribute)]
  }

  private func candidate(
    _ el: AXUIElement, role: String, subrole: String, window: AXUIElement, bounds: CGRect
  ) -> Control? {
    guard
      [
        kAXButtonRole, kAXCheckBoxRole, kAXRadioButtonRole, kAXTextFieldRole, kAXTextAreaRole,
        kAXScrollBarRole,
      ].contains(role),
      attribute(el, kAXEnabledAttribute) as? Bool == true,
      attribute(el, kAXHiddenAttribute) as? Bool != true,
      let parent = axElement(attribute(el, kAXWindowAttribute)), CFEqual(parent, window),
      let rect = axFrame(el), bounds.contains(CGPoint(x: rect.midX, y: rect.midY)),
      rect.minY >= bounds.minY + 18
    else { return nil }
    guard
      ![
        kAXCloseButtonSubrole, kAXMinimizeButtonSubrole, kAXZoomButtonSubrole,
        kAXFullScreenButtonSubrole,
      ].contains(subrole)
    else { return nil }
    let descriptions = [
      kAXTitleAttribute, kAXDescriptionAttribute, kAXPlaceholderValueAttribute, kAXHelpAttribute,
    ].map { axString(el, $0) }
    guard !WindowPolicy.blockedControl(descriptions.joined(separator: " ")) else { return nil }
    var label = descriptions.first(where: { !$0.isEmpty }) ?? ""
    var kind = "click"
    var previous: String?
    var number: Double?
    var confirm = WindowPolicy.needsApproval(descriptions.joined(separator: " "))
    if [kAXTextFieldRole, kAXTextAreaRole, kAXScrollBarRole].contains(role) {
      var editable: DarwinBoolean = false
      guard
        AXUIElementIsAttributeSettable(el, kAXValueAttribute as CFString, &editable) == .success,
        editable.boolValue
      else { return nil }
      if role == kAXScrollBarRole {
        guard axString(el, kAXOrientationAttribute) == kAXVerticalOrientationValue,
          let value = attribute(el, kAXValueAttribute) as? NSNumber
        else { return nil }
        kind = "scroll"
        label = "垂直滚动条"
        number = value.doubleValue
      } else {
        guard let current = attribute(el, kAXValueAttribute) as? String, current.utf8.count <= 16000
        else { return nil }
        kind = "fill"
        previous = current
        if label.isEmpty { label = "普通文本框" }
        confirm = confirm || !current.isEmpty
      }
    } else {
      var names: CFArray?
      guard !label.isEmpty, AXUIElementCopyActionNames(el, &names) == .success,
        (names as? [String])?.contains(kAXPressAction) == true
      else { return nil }
      number = (attribute(el, kAXValueAttribute) as? NSNumber)?.doubleValue
      confirm = confirm || role != kAXButtonRole
    }
    guard label.count <= 140, label.rangeOfCharacter(from: .controlCharacters) == nil else {
      return nil
    }
    return Control(
      element: el, kind: kind, role: role, label: label, frame: rect, previous: previous,
      number: number, confirm: confirm)
  }

  private func inspect(_ frame: CGRect) throws -> [Control] {
    guard let window = try resolve(frame) else { return [] }
    var queue = [window]
    var index = 0
    var items = [Control]()
    let started = ProcessInfo.processInfo.systemUptime
    while index < queue.count && index < 450 && items.count < 90 {
      try lifetime.check()
      guard ProcessInfo.processInfo.systemUptime - started < 2.5 else { break }
      let el = queue[index]
      index += 1
      let role = axString(el, kAXRoleAttribute)
      let subrole = axString(el, kAXSubroleAttribute)
      if role == kAXSheetRole || role == kAXPopoverRole {
        throw WindowIssue("检测到弹窗，已暂停。请先关闭弹窗再继续")
      }
      if subrole == kAXSecureTextFieldSubrole
        || (role == kAXTextFieldRole
          && [kAXTitleAttribute, kAXDescriptionAttribute, kAXPlaceholderValueAttribute].contains {
            WindowPolicy.secret(axString(el, $0))
          })
      {
        throw WindowIssue("检测到敏感输入框，已阻止共享这张画面")
      }
      if control,
        let item = candidate(el, role: role, subrole: subrole, window: window, bounds: frame)
      {
        items.append(item)
      }
      if queue.count < 450
        && ![kAXTextFieldRole, kAXTextAreaRole, kAXStaticTextRole].contains(role)
      {
        var children: CFArray?
        if AXUIElementCopyAttributeValues(
          el, kAXChildrenAttribute as CFString, 0, min(450 - queue.count, 100), &children)
          == .success,
          let list = children as? [AXUIElement]
        {
          queue.append(contentsOf: list)
        }
      }
    }
    return items
  }

  // Warm Vision on a fixed, synthetic label while the user picks a window.
  // No real window pixels are acquired before the first authorized view tool.
  private static let recognitionReady = Task.detached(priority: .utility) {
    guard
      let ctx = CGContext(
        data: nil, width: 360, height: 110, bitsPerComponent: 8, bytesPerRow: 0,
        space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue)
    else { return }
    ctx.setFillColor(CGColor(gray: 1, alpha: 1))
    ctx.fill(CGRect(x: 0, y: 0, width: 360, height: 110))
    let label = NSAttributedString(
      string: "GPTBot 共享窗口",
      attributes: [.font: CTFontCreateWithName("Helvetica" as CFString, 32, nil)])
    ctx.textPosition = CGPoint(x: 20, y: 45)
    CTLineDraw(CTLineCreateWithAttributedString(label), ctx)
    if let synthetic = ctx.makeImage() { try? privateTextCheck(synthetic) }
  }
  nonisolated static func prepareRecognition() { _ = recognitionReady }
  private static func privateTextCheck(_ image: CGImage) throws {
    // Local, best-effort detection even when read-only access has no AX tree.
    let recognition = VNRecognizeTextRequest()
    recognition.recognitionLevel = .accurate
    recognition.usesLanguageCorrection = false
    recognition.recognitionLanguages = ["zh-Hans", "en-US"]
    do {
      try VNImageRequestHandler(cgImage: image, options: [:]).perform([recognition])
    } catch { throw WindowIssue("未能完成本机画面隐私检查，已停止传送") }
    for line in recognition.results ?? [] {
      if let text = line.topCandidates(1).first?.string, WindowPolicy.secret(text) {
        throw WindowIssue("画面可能包含密码、验证码或密钥，已阻止传送")
      }
    }
  }
  private func safeJPEG(_ image: CGImage) throws -> String {
    try Self.privateTextCheck(image)
    guard
      let bytes = NSBitmapImageRep(cgImage: image).representation(
        using: .jpeg, properties: [.compressionFactor: 0.86]),
      bytes.count <= 4 * 1024 * 1024
    else { throw WindowIssue("画面过大，请缩小共享窗口") }
    return bytes.base64EncodedString()
  }

  func view() async throws -> [String: Any] {
    try lifetime.check()
    await Self.recognitionReady.value
    controls.removeAll()
    generation += 1
    let current = generation
    let (frame, title) = try identity()
    let items = try inspect(frame)
    let source = document()
    let cfg = SCStreamConfiguration()
    let scale = min(
      2, Float(filter.pointPixelScale), Float(1500 / frame.width), Float(1100 / frame.height))
    cfg.width = max(1, Int(frame.width * CGFloat(scale)))
    cfg.height = max(1, Int(frame.height * CGFloat(scale)))
    cfg.showsCursor = false
    cfg.capturesAudio = false
    if #available(macOS 14.2, *) { cfg.includeChildWindows = false }
    cfg.ignoreShadowsSingleWindow = true
    cfg.scalesToFit = true
    let image: CGImage
    do {
      image = try await SCScreenshotManager.captureImage(contentFilter: filter, configuration: cfg)
    } catch { throw WindowIssue("macOS 未提供选定窗口画面，请重新选择并检查录屏权限") }
    try lifetime.check()
    let encoded = try safeJPEG(image)
    let (after, latestTitle) = try identity()
    guard current == generation, after.near(frame), latestTitle == title, document() == source
    else {
      throw WindowIssue("窗口在识别期间变化，请重新识别")
    }
    let sx = Double(image.width) / frame.width
    let sy = Double(image.height) / frame.height
    var available = [[String: Any]]()
    for item in items {
      let rect = frame.intersection(item.frame)
      guard !rect.isEmpty else { continue }
      sequence += 1
      controls[sequence] = item
      available.append([
        "ref": sequence, "kind": item.kind, "label": item.label, "confirm": item.confirm,
        "rect": [
          Int((rect.minX - frame.minX) * sx), Int((rect.minY - frame.minY) * sy),
          Int(rect.width * sx), Int(rect.height * sy),
        ],
      ])
    }
    previewDate = Date()
    previewFrame = frame
    previewTitle = title
    previewDocument = source
    return ["image": encoded, "controls": available, "width": image.width, "height": image.height]
  }

  @discardableResult
  func act(ref: Int, kind: String, value: String, approved: Bool) throws -> Bool {
    try lifetime.check()
    let original = controls[ref]
    controls.removeAll()
    generation += 1
    guard control, let item = original, item.kind == kind,
      Date().timeIntervalSince(previewDate) < 100, !item.confirm || approved
    else { throw WindowIssue("控件编号或审批已失效，请重新识别") }
    let (frame, title) = try identity()
    guard previewFrame.near(frame), title == previewTitle,
      let fresh = try inspect(frame).first(where: { $0.same(as: item) }),
      let expected = savedWindow, document() == previewDocument,
      let actual = axElement(attribute(fresh.element, kAXWindowAttribute)),
      CFEqual(expected, actual)
    else { throw WindowIssue("窗口、控件或原内容已变化，未执行，请重新识别") }
    var process: pid_t = 0
    guard AXUIElementGetPid(fresh.element, &process) == .success, process == pid else {
      throw WindowIssue("控件归属不明，未执行")
    }
    let status: AXError
    switch kind {
    case "click":
      guard value.isEmpty else { throw WindowIssue("无效的点击") }
      try lifetime.check()
      status = AXUIElementPerformAction(fresh.element, kAXPressAction as CFString)
    case "fill":
      guard !value.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
        value.unicodeScalars.count <= 600,
        value.rangeOfCharacter(from: .controlCharacters) == nil,
        value.rangeOfCharacter(from: .newlines) == nil, !WindowPolicy.secret(value)
      else { throw WindowIssue("只允许填写普通单行文本") }
      try lifetime.check()
      status = AXUIElementSetAttributeValue(
        fresh.element, kAXValueAttribute as CFString, value as CFString)
      // AX can acknowledge an ignored or normalized value. Never retry the
      // write automatically. Only the equality result leaves this process.
      try lifetime.check()
      guard status == .success,
        let parent = axElement(attribute(fresh.element, kAXWindowAttribute)),
        CFEqual(parent, expected), attribute(fresh.element, kAXValueAttribute) as? String == value
      else { return false }
    case "scroll":
      guard ["up", "down"].contains(value), let before = fresh.number, (0...1).contains(before)
      else { throw WindowIssue("滚动区无效") }
      let next = max(0, min(1, before + (value == "down" ? 0.35 : -0.35)))
      guard abs(next - before) > 0.001 else { throw WindowIssue("已经到达边界") }
      try lifetime.check()
      status = AXUIElementSetAttributeValue(
        fresh.element, kAXValueAttribute as CFString, NSNumber(value: next))
    default: throw WindowIssue("窗口操作不受支持")
    }
    // Some applications perform the action and still report AXError.failure.
    // Never attempt the action again on a missing acknowledgement.
    return status == .success
  }
}
