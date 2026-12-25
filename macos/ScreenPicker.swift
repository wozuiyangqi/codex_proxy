import ApplicationServices
import Cocoa
import ScreenCaptureKit

@MainActor
final class WindowPicker: NSObject, SCContentSharingPickerObserver {
  private var waiting: CheckedContinuation<SCContentFilter, Error>?
  private var selecting: String?
  private weak var sheet: NSWindow?
  private weak var parent: NSWindow?
  init(parent: NSWindow) {
    self.parent = parent
    super.init()
  }

  private func finish(_ result: Result<SCContentFilter, Error>) {
    guard let resume = waiting else { return }
    waiting = nil
    let system = SCContentSharingPicker.shared
    system.remove(self)
    system.isActive = false
    resume.resume(with: result)
  }
  func cancel() {
    selecting = nil
    if let active = sheet, let host = active.sheetParent {
      host.endSheet(active, returnCode: .cancel)
    }
    sheet = nil
    finish(.failure(WindowIssue("已取消窗口选择")))
  }
  nonisolated func contentSharingPicker(
    _ picker: SCContentSharingPicker, didCancelFor stream: SCStream?
  ) {
    Task { @MainActor in finish(.failure(WindowIssue("已取消窗口选择"))) }
  }
  nonisolated func contentSharingPicker(
    _ picker: SCContentSharingPicker, didUpdateWith filter: SCContentFilter, for stream: SCStream?
  ) {
    Task { @MainActor in finish(.success(filter)) }
  }
  nonisolated func contentSharingPickerStartDidFailWithError(_ error: Error) {
    Task { @MainActor in finish(.failure(WindowIssue("系统无法选择窗口，请检查屏幕录制设置后重试"))) }
  }

  @available(macOS 15.2, *)
  private func systemWindow() async throws -> (SCWindow, SCContentFilter) {
    let filter: SCContentFilter = try await withCheckedThrowingContinuation { callback in
      waiting = callback
      let picker = SCContentSharingPicker.shared
      var config = SCContentSharingPickerConfiguration()
      config.allowedPickerModes = [.singleWindow]
      config.allowsChangingSelectedContent = false
      config.excludedWindowIDs = NSApp.windows.map { $0.windowNumber }.filter { $0 > 0 }
      config.excludedBundleIDs = WindowPolicy.excluded + [Bundle.main.bundleIdentifier ?? ""]
      picker.defaultConfiguration = config
      picker.maximumStreamCount = 1
      picker.add(self)
      picker.isActive = true
      picker.present(using: .window)
    }
    guard filter.style == .window, filter.includedWindows.count == 1,
      let item = filter.includedWindows.first
    else {
      throw WindowIssue("请只选择一个可识别的应用窗口")
    }
    return (item, filter)
  }

  private func show(_ alert: NSAlert) async throws {
    guard let parent = parent, parent.isVisible, parent.attachedSheet == nil else {
      throw WindowIssue("请先返回 GPTBot 窗口")
    }
    alert.addButton(withTitle: "取消")
    alert.buttons.first?.keyEquivalent = ""
    alert.buttons.last?.keyEquivalent = "\r"
    sheet = alert.window
    parent.makeKeyAndOrderFront(nil)
    NSApp.activate(ignoringOtherApps: true)
    let response = await alert.beginSheetModal(for: parent)
    sheet = nil
    guard response == .alertFirstButtonReturn else { throw WindowIssue("已取消窗口共享") }
  }
  private func supported(_ window: SCWindow) -> Bool {
    guard let app = window.owningApplication else { return false }
    return app.processID != getpid() && !app.bundleIdentifier.isEmpty
      && app.bundleIdentifier != Bundle.main.bundleIdentifier && window.windowLayer == 0
      && window.frame.width >= 60 && window.frame.height >= 44
      && !WindowPolicy.blocked(bundle: app.bundleIdentifier, title: window.title ?? "")
  }
  // On macOS 14–15.1 a system-picked filter does not expose the SCWindow
  // needed for exact AX matching. Keep the approved list in Cocoa only.
  private func legacyWindow(_ id: String) async throws -> (SCWindow, SCContentFilter) {
    guard CGPreflightScreenCaptureAccess() || CGRequestScreenCaptureAccess() else {
      throw WindowIssue("请在系统设置中允许 GPTBot 录屏，再重新打开应用")
    }
    let available = try await SCShareableContent.excludingDesktopWindows(
      true, onScreenWindowsOnly: true)
    let items = available.windows.filter {
      supported($0) && $0.isOnScreen && !($0.title ?? "").isEmpty
    }
    guard !items.isEmpty, selecting == id else { throw WindowIssue("没有可共享的窗口，请打开目标窗口后重试") }
    let choice = NSPopUpButton(frame: NSRect(x: 0, y: 0, width: 365, height: 30))
    // Adding equal titles via addItem(withTitle:) would drop a window.
    for (n, item) in items.enumerated() {
      choice.addItem(
        withTitle: "\(n+1) · \(item.owningApplication?.applicationName ?? "") — \(item.title ?? "")"
      )
    }
    let alert = NSAlert()
    alert.messageText = "选取一个窗口"
    alert.informativeText = "只有下面选择的窗口可供本轮使用。"
    alert.accessoryView = choice
    alert.addButton(withTitle: "下一步")
    try await show(alert)
    guard items.indices.contains(choice.indexOfSelectedItem) else { throw WindowIssue("选择无效") }
    let item = items[choice.indexOfSelectedItem]
    return (item, SCContentFilter(desktopIndependentWindow: item))
  }

  func choose(_ request: WindowRequest) async throws -> (WindowTarget, String) {
    guard selecting == nil else { throw WindowIssue("已有一个窗口选择器") }
    if request.mode != "read", !AXIsProcessTrusted() {
      let options = [kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String: true]
      _ = AXIsProcessTrustedWithOptions(options as CFDictionary)
      throw WindowIssue("操作窗口需要辅助功能权限。请在系统设置的「隐私与安全性」中为 GPTBot 开启辅助功能，再重新选择窗口。也可以选「仅识别」。")
    }
    selecting = request.lease
    defer { if selecting == request.lease { selecting = nil } }
    let pair: (SCWindow, SCContentFilter)
    if #available(macOS 15.2, *) {
      pair = try await systemWindow()
    } else {
      pair = try await legacyWindow(request.lease)
    }
    guard selecting == request.lease, supported(pair.0), let owner = pair.0.owningApplication else {
      throw WindowIssue("该窗口不支持共享。请选择单个普通应用窗口，避开 GPTBot、终端、密码和系统管理工具。")
    }
    let app = owner.applicationName
    let title = String((pair.0.title ?? "").prefix(95))
    let target = try WindowTarget(window: pair.0, filter: pair.1, control: request.mode != "read")
    let alert = NSAlert()
    alert.messageText = "把「\(app)」的一个窗口共享给 \(request.member)？"
    let scope =
      request.mode == "auto"
      ? "可自动点击、滚动和填入普通文字，替换已有文字时会再询问。"
      : request.mode == "confirm" ? "每次操作前会等你确认。" : "该成员只能查看，不能操作。"
    alert.informativeText =
      "\(title)\n\(request.modeName) · \(request.duration)\n\n\(scope) 发送任务后，所选窗口的画面和控件信息会交给 Codex。请避开敏感信息。你可以随时在浮条上停止共享。"
    alert.addButton(withTitle: "共享此窗口")
    try await show(alert)
    guard selecting == request.lease, WindowTarget.info(target.windowID, pid: target.pid) != nil
    else {
      throw WindowIssue("目标窗口已不可用，请重新选择")
    }
    return (target, app)
  }
}
