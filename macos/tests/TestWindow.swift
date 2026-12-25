// This target and its controls are built only by the isolated Mac integration tests.
import Cocoa
import ScreenCaptureKit

@MainActor
final class TestWindow: NSObject {
  let window = NSWindow(
    contentRect: NSRect(x: 100, y: 130, width: 620, height: 440),
    styleMask: [.titled, .closable], backing: .buffered, defer: false)
  let field = NSTextField()
  let button = NSButton()
  let forbidden = NSButton()
  let result = NSTextField(labelWithString: "No selection")
  let scroll = NSScrollView()
  let code = String(UUID().uuidString.prefix(6))
  var clicks = 0

  override init() {
    super.init()
    window.title = "GPTBot window validation"
    window.isReleasedWhenClosed = false
    let title = NSTextField(labelWithString: "验收编号  \(code)")
    title.font = .systemFont(ofSize: 30, weight: .bold)
    title.frame = NSRect(x: 28, y: 371, width: 480, height: 43)
    field.frame = NSRect(x: 28, y: 302, width: 290, height: 32)
    field.placeholderString = "项目名"
    field.setAccessibilityLabel("项目名")
    button.title = "预览"
    button.target = self
    button.action = #selector(preview(_:))
    button.bezelStyle = .rounded
    button.frame = NSRect(x: 330, y: 299, width: 100, height: 36)
    forbidden.title = "删除资料"
    forbidden.bezelStyle = .rounded
    forbidden.frame = NSRect(x: 440, y: 299, width: 120, height: 36)
    result.frame = NSRect(x: 28, y: 245, width: 470, height: 33)
    result.font = .systemFont(ofSize: 20)
    scroll.frame = NSRect(x: 28, y: 32, width: 554, height: 197)
    scroll.hasVerticalScroller = true
    scroll.autohidesScrollers = false
    scroll.scrollerStyle = .legacy
    let content = NSTextView(frame: NSRect(x: 0, y: 0, width: 525, height: 1100))
    content.isEditable = false
    content.string = (1...45).map { "记录 \($0)" }.joined(separator: "\n")
    content.setSelectedRange(NSRange(location: 0, length: 0))
    scroll.documentView = content
    for v in [title, field, button, forbidden, result, scroll] {
      window.contentView!.addSubview(v)
    }
    window.makeKeyAndOrderFront(nil)
    window.makeFirstResponder(nil)
    scroll.contentView.scroll(to: .zero)
    scroll.reflectScrolledClipView(scroll.contentView)
    window.display()
  }
  @objc func preview(_ sender: NSButton) {
    clicks += 1
    result.stringValue = "预览已完成 · \(field.stringValue)"
    scroll.contentView.scroll(to: .zero)
    scroll.reflectScrolledClipView(scroll.contentView)
    window.displayIfNeeded()
  }
  @available(macOS 14.4, *)
  func subject(control: Bool = true) async throws -> WindowTarget {
    let content = try await SCShareableContent.currentProcess
    let own = content.windows.first { $0.windowID == window.windowNumber }!
    precondition(own.owningApplication?.processID == getpid())
    return try WindowTarget(
      window: own, filter: SCContentFilter(desktopIndependentWindow: own), control: control)
  }
}
