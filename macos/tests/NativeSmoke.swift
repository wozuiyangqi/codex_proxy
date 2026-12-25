import Cocoa
import ScreenCaptureKit

// Some apps accept AXSetValue but reject or transform the submitted text.
final class IgnoredField: NSTextField {
  override func setAccessibilityValue(_ accessibilityValue: Any?) {}
}

@main
struct NativeSmoke {
  @MainActor static func main() {
    let app = NSApplication.shared
    app.setActivationPolicy(.accessory)
    app.activate(ignoringOtherApps: true)
    setbuf(stdout, nil)
    Task { @MainActor in
      guard #available(macOS 14.4, *) else { exit(77) }
      do {
        try await exercise()
        print(
          "PASS own NSWindow capture, AX controls, risk, stale targets, confirmation, scroll, stop")
        app.terminate(nil)
      } catch {
        print("FAIL:", error)
        exit(1)
      }
    }
    DispatchQueue.main.asyncAfter(deadline: .now() + 75) { exit(2) }
    app.run()
  }
  @available(macOS 14.4, *)
  @MainActor static func exercise() async throws {
    precondition(WindowPolicy.blocked(bundle: "com.apple.Terminal", title: ""))
    precondition(WindowPolicy.blocked(bundle: "com.apple.systempreferences", title: ""))
    precondition(WindowPolicy.blockedControl("发送邮件"))
    precondition(WindowPolicy.blockedControl("Move to Trash"))
    precondition(WindowPolicy.blockedControl("立即订阅"))
    precondition(WindowPolicy.needsApproval("另存为"))
    precondition(!WindowPolicy.blockedControl("下一个"))
    precondition(!WindowPolicy.needsApproval("预览"))
    let sample = TestWindow()
    try await Task.sleep(nanoseconds: 350_000_000)
    let reader = try await sample.subject(control: false)
    print("Selected test window")
    let shot = try await reader.view()
    precondition((shot["controls"] as! [[String: Any]]).isEmpty)
    let jpeg = Data(base64Encoded: shot["image"] as! String)!
    precondition(NSImage(data: jpeg) != nil)
    let target = try await sample.subject()
    func refs() async throws -> [[String: Any]] {
      let snapshot = try await target.view()
      return snapshot["controls"] as! [[String: Any]]
    }
    func find(_ list: [[String: Any]], _ name: String) throws -> Int {
      guard let entry = list.first(where: { $0["kind"] as? String == name }) else {
        print("No \(name) in fixture", list)
        throw WindowIssue("控件缺失")
      }
      return entry["ref"] as! Int
    }
    func denied(_ body: () async throws -> Void) async throws {
      do {
        try await body()
        fatalError("Unexpected action")
      } catch let issue as WindowIssue { print("Blocked:", issue.message) }
    }
    let original = try await refs()
    try await denied { try await reader.act(ref: 1, kind: "click", value: "", approved: true) }
    print("Observed", original)
    precondition(!original.contains { ($0["label"] as! String).contains("删除") })
    let text = try find(original, "fill")
    let filled = try await target.act(ref: text, kind: "fill", value: "测试文字", approved: false)
    precondition(filled)
    precondition(sample.field.stringValue == "测试文字")
    try await denied { try await target.act(ref: text, kind: "fill", value: "重复", approved: true) }
    let replace = try find(try await refs(), "fill")
    try await denied {
      try await target.act(ref: replace, kind: "fill", value: "覆盖", approved: false)
    }
    let changed = try find(try await refs(), "fill")
    sample.field.stringValue = "他人编辑"
    try await denied {
      try await target.act(ref: changed, kind: "fill", value: "覆盖", approved: true)
    }
    precondition(sample.field.stringValue == "他人编辑")
    let ok = try find(try await refs(), "fill")
    try await target.act(ref: ok, kind: "fill", value: "已确认", approved: true)
    let button = try find(try await refs(), "click")
    sample.button.title = "其他按钮"
    try await denied { try await target.act(ref: button, kind: "click", value: "", approved: true) }
    sample.button.title = "预览"
    let inactive = try find(try await refs(), "click")
    sample.button.isEnabled = false
    try await denied {
      try await target.act(ref: inactive, kind: "click", value: "", approved: true)
    }
    sample.button.isEnabled = true
    let old = try find(try await refs(), "click")
    _ = try await refs()
    try await denied { try await target.act(ref: old, kind: "click", value: "", approved: false) }
    let click = try find(try await refs(), "click")
    print("Pressing")
    let acknowledged = try await target.act(ref: click, kind: "click", value: "", approved: false)
    print("System acknowledged press:", acknowledged)
    try await Task.sleep(nanoseconds: 200_000_000)
    precondition(sample.clicks == 1 && sample.result.stringValue.contains("已确认"))
    let position = sample.scroll.contentView.bounds.origin.y
    let bar = try find(try await refs(), "scroll")
    print("Scrolling")
    try await target.act(ref: bar, kind: "scroll", value: "down", approved: false)
    try await Task.sleep(nanoseconds: 120_000_000)
    precondition(sample.scroll.contentView.bounds.origin.y != position)
    let ignored = IgnoredField(frame: NSRect(x: 300, y: 246, width: 211, height: 24))
    ignored.setAccessibilityLabel("不可写")
    sample.window.contentView!.addSubview(ignored)
    sample.window.display()
    let ignoredControls = try await refs()
    guard
      let ignoredID = ignoredControls.first(where: { $0["label"] as? String == "不可写" })?["ref"]
        as? Int
    else { throw WindowIssue("测试字段未找到") }
    let receipt = try await target.act(ref: ignoredID, kind: "fill", value: "验证失败", approved: true)
    print(
      "Read-back of ignored input, acknowledged:", receipt, "still empty:",
      ignored.stringValue.isEmpty)
    guard !receipt, ignored.stringValue.isEmpty else { throw WindowIssue("目标没有接受文字，不能报告成功") }
    ignored.removeFromSuperview()
    let last = try find(try await refs(), "click")
    target.revoke()
    try await denied { try await target.act(ref: last, kind: "click", value: "", approved: true) }
    try await denied { _ = try await target.view() }
    precondition(sample.clicks == 1)
    let expired = try await sample.subject()
    expired.limit(Date.distantPast)
    try await denied { _ = try await expired.view() }
    let sensitive = NSTextField(labelWithString: "API KEY")
    sensitive.font = .systemFont(ofSize: 28, weight: .bold)
    sensitive.frame = NSRect(x: 340, y: 365, width: 230, height: 48)
    sample.window.contentView!.addSubview(sensitive)
    sample.window.display()
    try await Task.sleep(nanoseconds: 250_000_000)
    try await denied { _ = try await reader.view() }
    sensitive.removeFromSuperview()
    let secure = NSSecureTextField(frame: NSRect(x: 30, y: 220, width: 130, height: 24))
    sample.window.contentView!.addSubview(secure)
    let guarded = try await sample.subject()
    try await denied { _ = try await guarded.view() }
    sample.window.close()
    try await denied { _ = try await reader.view() }
  }
}
