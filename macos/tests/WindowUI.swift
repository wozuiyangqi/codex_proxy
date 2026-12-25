// Isolated WebKit acceptance client for tests.screen_live --ui.
// All pages and test credentials belong to the fixture's temporary service.
// No input events, screen capture or system permissions for other applications.
import Cocoa
import WebKit

@main
@MainActor
struct WindowUI {
  struct Input: Decodable {
    var port: Int
    var username: String
    var password: String
    var live: Bool
    var previews: String?
  }

  static func main() {
    let app = NSApplication.shared
    app.setActivationPolicy(.accessory)
    setbuf(stdout, nil)
    Task { @MainActor in
      do {
        let input = try JSONDecoder().decode(
          Input.self, from: FileHandle.standardInput.readDataToEndOfFile())
        try await exercise(input)
        print(
          "PASS WebKit member setting, one-turn default, grant, stop"
            + (input.live ? ", live approval, highlighted field and cleanup" : ""))
        app.terminate(nil)
      } catch {
        print("FAIL WebKit", (error as NSError).localizedDescription)
        exit(1)
      }
    }
    DispatchQueue.main.asyncAfter(deadline: .now() + 165) { exit(2) }
    app.run()
  }

  static func exercise(_ test: Input) async throws {
    let cfg = WKWebViewConfiguration()
    cfg.websiteDataStore = .nonPersistent()
    let web = WKWebView(frame: .zero, configuration: cfg)
    let window = NSWindow(
      contentRect: NSRect(x: 40, y: 65, width: 1190, height: 774),
      styleMask: [.titled, .resizable], backing: .buffered, defer: false)
    window.contentView = web
    window.title = "GPTBot · 本地窗口验收"
    window.makeKeyAndOrderFront(nil)
    defer { window.orderOut(nil) }
    let service = URL(string: "http://127.0.0.1:\(test.port)/")!
    web.load(URLRequest(url: service))
    let pause: UInt64 = 120_000_000
    for _ in 0..<100 {
      if !web.isLoading && web.url == service { break }
      try await Task.sleep(nanoseconds: pause)
    }
    guard web.url == service else { throw CocoaError(.fileReadNoSuchFile) }
    func js(_ script: String, _ args: [String: Any] = [:]) async throws {
      let prefix = """
        const q=s=>document.querySelector(s)
        const put=(el,value,event='input')=>{
            el.value=value
            el.dispatchEvent(new Event(event,{bubbles:true}))
        }
        const wait=async (f,label)=>{
            for(let i=0;i<420;i++){
                if(f()){
                    await new Promise(r=>setTimeout(r,60))
                    if(f())return
                }
                await new Promise(r=>setTimeout(r,150))
            }
            throw new Error('Timeout '+label)
        }
        """
      do {
        try await withCheckedThrowingContinuation { (done: CheckedContinuation<Void, Error>) in
          web.callAsyncJavaScript(prefix + "\n" + script, arguments: args, in: nil, in: .page) {
            done.resume(with: $0.map { _ in () })
          }
        }
      } catch {
        let info = (error as NSError).userInfo
        print("WebKit:", info["WKJavaScriptExceptionMessage"] ?? "UI assertion failed")
        throw error
      }
    }
    func snap(_ name: String) async throws {
      guard let previews = test.previews else { return }
      try await Task.sleep(nanoseconds: 250_000_000)
      let cfg = WKSnapshotConfiguration()
      cfg.afterScreenUpdates = true
      let ns = try await web.takeSnapshot(configuration: cfg)
      let data = NSBitmapImageRep(data: ns.tiffRepresentation!)!.representation(
        using: .png, properties: [:])!
      try data.write(to: URL(fileURLWithPath: previews).appendingPathComponent(name + ".png"))
    }
    try await js(
      """
      await wait(()=>q('input[autocomplete=current-password]'),'temporary login')
      put(q('input[autocomplete=username]'),user)
      put(q('input[autocomplete=current-password]'),pass)
      q('.login-action').click()
      const room=()=>[...document.querySelectorAll('button.room')].find(b=>b.textContent.includes('窗口验收'))
      await wait(room,'fixture room')
      if(!room().classList.contains('active'))room().click()
      await wait(()=>q('.roomname h1')?.textContent==='窗口验收'&&q('.window-tool:not(:disabled)'),'window action')
      q('.window-tool').click()
      await wait(()=>q('.window-setup .picker button'),'permissions link')
      if(!q('.window-setup button[type=submit]').disabled) throw new Error('missing capability')
      q('.window-setup .picker button').click()
      await wait(()=>q('[aria-label=屏幕权限]'),'profile')
      put(q('[aria-label=屏幕权限]'),'auto','change')
      q('dialog[open] button[type=submit]').click()
      await wait(()=>q('.window-setup input[value=auto]')?.checked,'cap and default mode')
      if(q('[aria-label=窗口授权时长]').value!=='0')throw new Error('unexpected time limit')
      """, ["user": test.username, "pass": test.password])
    print("PASS WebKit profile and task duration")
    try await snap("window-selection")
    try await js(
      """
      q('.window-setup input[value=read]').click()
      put(q('[aria-label=窗口授权时长]'),'60','change')
      await wait(()=>q('.window-setup input[value=read]').checked,'read selected')
      q('.window-setup button[type=submit]').click()
      await wait(()=>q('.window-status .stop'),'lease')
      if(q('.window-status img'))throw new Error('unrequested image')
      """)
    window.setContentSize(NSSize(width: 680, height: 540))
    try await Task.sleep(nanoseconds: 250_000_000)
    try await snap("window-compact")
    try await js(
      """
      const stop=q('.window-status .stop').getBoundingClientRect()
      if(stop.width<35 || stop.right>innerWidth || stop.left<0)throw new Error('stop clipped')
      q('.window-status .stop').click()
      await wait(()=>!q('.window-status'),'stop')
      """)
    if !test.live { return }
    window.setContentSize(NSSize(width: 1190, height: 774))
    try await Task.sleep(nanoseconds: 250_000_000)
    try await js(
      """
      q('.window-tool').click()
      await wait(()=>q('.window-setup input[value=confirm]'),'confirm option')
      q('.window-setup input[value=confirm]').click()
      await wait(()=>q('.window-setup input[value=confirm]').checked,'confirm selected')
      q('.window-setup button[type=submit]').click()
      await wait(()=>q('.window-status .stop'),'reselected')
      put(q('.compose textarea'),'用窗口工具识别测试窗口，调用填写工具申请把“春季计划”填入「项目名」，填后再看一次核实结果。不要点击其他控件。')
      await wait(()=>q('.compose .send:not(:disabled)'),'send enabled')
      q('.compose .send').click()
      await wait(()=>q('.window-status.pending .frame i')&&q('.window-status.pending .btn.dark:not(:disabled)'),'confirm sheet')
      if(q('.window-status pre').textContent!=='春季计划'||!q('.window-status strong').textContent.includes('项目名'))
          throw new Error('unexpected operation')
      """)
    print("PASS WebKit live approval, text and marker")
    try await snap("window-confirmation")
    try await js(
      """
      q('.window-status .frame button').click()
      await wait(()=>q('.window-status dialog[open] .full i'),'larger marked preview')
      q('.window-status .large .icon').click()
      q('.window-status .btn.dark').click()
      await wait(()=>!q('.window-status')&&!q('.compose .send.stop'),'auto-release')
      """)
  }
}
