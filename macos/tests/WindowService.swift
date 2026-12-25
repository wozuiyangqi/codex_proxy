// Opt-in test harness. The only selectable window belongs to this process.
// It exercises the production channel and Python service without granting
// macOS access to another application. Never included in GPTBot.app.
import Cocoa
import ScreenCaptureKit

@main
struct WindowService {
  @MainActor static func main() {
    let app = NSApplication.shared
    app.setActivationPolicy(.accessory)
    guard #available(macOS 14.4, *) else { exit(77) }
    let args = CommandLine.arguments
    guard args.count == 3 || args.count == 4 else { exit(2) }
    let service = URL(fileURLWithPath: args[1], isDirectory: true)
    let folder = URL(fileURLWithPath: args[2], isDirectory: true)
    let process = Process()
    process.executableURL = service.appendingPathComponent("runtime/bin/python")
    let probe = URL(fileURLWithPath: FileManager.default.currentDirectoryPath)
      .appendingPathComponent("macos/tests/window_probe.py")
    process.arguments = [
      "-I", "-B", "-S",
      args.count == 4 ? probe.path : service.appendingPathComponent("server.py").path,
    ]
    process.currentDirectoryURL = folder
    var env = ProcessInfo.processInfo.environment
    env["SWARM_DATA_DIR"] = folder.path
    process.environment = env
    let fixture = TestWindow()
    let channel = try! WindowChannel(
      choose: { request in
        let target = try await fixture.subject(control: request.mode != "read")
        return (target, "测试便笺")
      }, dismiss: {})
    channel.prepare(process)
    func quit() {
      channel.stop()
      if process.isRunning { process.terminate() }
      app.terminate(nil)
    }
    process.terminationHandler = { child in
      DispatchQueue.main.async { exit(child.terminationStatus) }
    }
    try! process.run()
    channel.start()
    // Read the real UI state over a test-only pipe. Only fixed operations are
    // supported; neither this interface nor the fixture exists in the app.
    if args.count == 3 {
      DispatchQueue.global().async {
        while let op = readLine() {
          DispatchQueue.main.async {
            if op == "stop" { channel.stop() }
            if op == "end" {
              quit()
              return
            }
            if op == "state" || op == "stop" {
              let current: [String: Any] = [
                "code": fixture.code, "text": fixture.field.stringValue,
                "clicks": fixture.clicks, "result": fixture.result.stringValue,
                "y": fixture.scroll.contentView.bounds.origin.y,
              ]
              var payload = try! JSONSerialization.data(withJSONObject: current)
              payload.append(10)
              FileHandle.standardOutput.write(payload)
            }
          }
        }
        DispatchQueue.main.async { quit() }
      }
    }
    DispatchQueue.main.asyncAfter(deadline: .now() + 360) { quit() }
    app.run()
  }
}
