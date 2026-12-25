import Cocoa
import WebKit

struct ServiceInfo: Decodable {
    let port: Int
    let setup: String
    let data: String
}

final class App: NSObject, NSApplicationDelegate, NSWindowDelegate, WKUIDelegate, WKNavigationDelegate, WKScriptMessageHandler, WKDownloadDelegate {
    var window: NSWindow!
    var web: WKWebView!
    var splash: NSTextField!
    var server: Process?
    let recording = MeetingHost()
    var windowChannel:WindowChannel?
    var info: ServiceInfo?
    var quitting=false
    var didShowError=false
    var downloads=[ObjectIdentifier:URL]()
    var support:URL {
        if let value=ProcessInfo.processInfo.environment["SWARM_DATA_DIR"], !value.isEmpty {
            return URL(fileURLWithPath:value,isDirectory:true)
        }
        if let path=UserDefaults.standard.string(forKey:"SwarmFolder") {
            return URL(fileURLWithPath:path,isDirectory:true)
        }
        return FileManager.default.urls(for:.applicationSupportDirectory,in:.userDomainMask).first!.appendingPathComponent("CodexSwarm")
    }

    func applicationDidFinishLaunching(_ note: Notification) {
        buildMenu()
        let cfg=WKWebViewConfiguration()
        cfg.userContentController.add(self,name:"swarm")
        cfg.userContentController.addScriptMessageHandler(recording,contentWorld:.page,name:"meeting")
        let site=MeetingWebView(frame:.zero,configuration:cfg)
        web=site
        recording.allowed={ [weak self] url in self?.local(url) == true }
        recording.notify={ [weak self] in self?.event("swarm-audio","pending") }
        site.enableRecordingDrops(recording)
        web.uiDelegate=self
        web.navigationDelegate=self
        web.allowsBackForwardNavigationGestures=false
        let screen=NSScreen.main?.visibleFrame ?? NSRect(x:0,y:0,width:1340,height:900)
        let size=NSSize(width:min(1320,screen.width-50),height:min(880,screen.height-50))
        window=NSWindow(contentRect:NSRect(origin:.zero,size:size),styleMask:[.titled,.resizable,.closable,.miniaturizable],backing:.buffered,defer:false)
        window.title="GPTBot"
        recording.window=window
        window.delegate=self
        window.contentMinSize=NSSize(width:680,height:540)
        window.isReleasedWhenClosed=false
        window.contentView=web
        window.center()
        window.setFrameAutosaveName("SwarmWindow")
        splash=NSTextField(labelWithString:"正在启动 GPTBot…")
        splash.font = .systemFont(ofSize:16,weight:.medium)
        splash.alignment = .center
        splash.textColor = .secondaryLabelColor
        splash.translatesAutoresizingMaskIntoConstraints=false
        web.addSubview(splash)
        NSLayoutConstraint.activate([splash.centerXAnchor.constraint(equalTo:web.centerXAnchor),splash.centerYAnchor.constraint(equalTo:web.centerYAnchor)])
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps:true)
        start()
    }
    func application(_ application: NSApplication, open urls: [URL]) {
        recording.offer(urls)
    }
    func buildMenu(){
        let bar=NSMenu()
        func submenu(_ name:String)->NSMenu{
            let item=NSMenuItem(title:name,action:nil,keyEquivalent:"")
            bar.addItem(item)
            let menu=NSMenu(title:name)
            bar.setSubmenu(menu,for:item)
            return menu
        }
        let app=submenu("GPTBot")
        app.addItem(withTitle:"关于 GPTBot",action:#selector(NSApplication.orderFrontStandardAboutPanel(_:)),keyEquivalent:"")
        let release=app.addItem(withTitle:"停止共享窗口",action:#selector(stopScreen),keyEquivalent:".")
        release.keyEquivalentModifierMask=[.command,.option]
        app.addItem(.separator())
        app.addItem(withTitle:"打开数据目录",action:#selector(openDirectory),keyEquivalent:"")
        app.addItem(withTitle:"切换数据目录…",action:#selector(chooseDirectory),keyEquivalent:"")
        app.addItem(withTitle:"恢复默认数据目录",action:#selector(defaultDirectory),keyEquivalent:"")
        app.addItem(.separator())
        app.addItem(withTitle:"隐藏 GPTBot",action:#selector(NSApplication.hide(_:)),keyEquivalent:"h")
        app.addItem(withTitle:"退出 GPTBot",action:#selector(NSApplication.terminate(_:)),keyEquivalent:"q")
        recording.addMenuItems(to:submenu("会议"))
        let edit=submenu("编辑")
        for (title,selector,key) in [("撤销","undo:","z"),("重做","redo:","Z"),("剪切","cut:","x"),("复制","copy:","c"),("粘贴","paste:","v"),("全选","selectAll:","a")] {
            edit.addItem(withTitle:title,action:Selector(selector),keyEquivalent:key)
        }
        let view=submenu("显示")
        view.addItem(withTitle:"刷新",action:#selector(reload),keyEquivalent:"r")
        view.addItem(withTitle:"关闭窗口",action:#selector(NSWindow.performClose(_:)),keyEquivalent:"w")
        let win=submenu("窗口")
        win.addItem(withTitle:"最小化",action:#selector(NSWindow.miniaturize(_:)),keyEquivalent:"m")
        win.addItem(withTitle:"缩放",action:#selector(NSWindow.zoom(_:)),keyEquivalent:"")
        NSApp.windowsMenu=win
        NSApp.mainMenu=bar
    }
    @objc func stopScreen(){windowChannel?.stop()}
    @objc func reload(){web.reload()}
    @objc func openDirectory(){
        if let data=info?.data {NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath:data)])}
        else {NSWorkspace.shared.open(support)}
    }
    @objc func chooseDirectory(){
        folderPanel {url in
            guard let dir=url else{return}
            let alert=NSAlert()
            alert.messageText="下次启动时使用所选数据目录？"
            alert.informativeText="只选择你信任的 GPTBot 目录。将使用其中的 .env 和 .runtime，不复制现有记录。同一份数据不能同时运行两个实例。"
            alert.addButton(withTitle:"确定")
            alert.addButton(withTitle:"取消")
            if alert.runModal() == .alertFirstButtonReturn {UserDefaults.standard.set(dir.path,forKey:"SwarmFolder")}
        }
    }
    @objc func defaultDirectory(){
        UserDefaults.standard.removeObject(forKey:"SwarmFolder")
        alert("下次启动将使用默认数据目录","原目录及聊天内容会保留。")
    }
    func start(){
        do{
            try FileManager.default.createDirectory(at:support,withIntermediateDirectories:true,attributes:[.posixPermissions:0o700])
            let dir=Bundle.main.resourceURL!.appendingPathComponent("Service")
            let proc=Process()
            proc.executableURL=dir.appendingPathComponent("runtime/bin/python")
            proc.arguments=["-I","-B","-S",dir.appendingPathComponent("server.py").path]
            proc.currentDirectoryURL=support
            let allowed:Set<String>=["HOME","USER","TMPDIR","LANG","LC_ALL","CODEX_HOME",
                "SSH_AUTH_SOCK","JAVA_HOME","MAVEN_HOME","M2_HOME","CONDA_EXE",
                "HTTPS_PROXY","HTTP_PROXY","ALL_PROXY","NO_PROXY","https_proxy","http_proxy","all_proxy","no_proxy"]
            var env=ProcessInfo.processInfo.environment.filter{allowed.contains($0.key)}
            env["SWARM_DATA_DIR"]=support.path
            env["PATH"]="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
            env["LANG"]="zh_CN.UTF-8"
            proc.environment=env
            let pipe=Pipe()
            proc.standardOutput=pipe
            proc.standardError=FileHandle.standardError
            let picker=WindowPicker(parent:window)
            let channel=try WindowChannel(choose:{ request in try await picker.choose(request) },
                                          dismiss:{picker.cancel()})
            windowChannel=channel
            channel.prepare(proc)
            proc.terminationHandler={ [weak self] _ in
                DispatchQueue.main.async{
                    guard let self=self,!self.quitting else{return}
                    self.failed("服务已停止。请检查所选数据目录和数据库是否被其他 GPTBot 实例占用。")
                }
            }
            server=proc
            try proc.run()
            channel.start()
            DispatchQueue.global().async {
                var data=Data()
                while data.count<16384 {
                    let part=pipe.fileHandleForReading.availableData
                    if part.isEmpty {break}
                    data.append(part)
                    if data.contains(10){break}
                }
                let entry=try? JSONDecoder().decode(ServiceInfo.self,from:data)
                DispatchQueue.main.async{
                    guard !self.quitting,let entry=entry else{return}
                    self.info=entry
                    self.recording.dataRoot=URL(fileURLWithPath:entry.data,isDirectory:true)
                    if let url=URL(string:"http://127.0.0.1:\(entry.port)/"){self.web.load(URLRequest(url:url))}
                }
            }
            DispatchQueue.main.asyncAfter(deadline:.now()+60){ [weak self] in
                guard let self=self,!self.quitting,self.info==nil else{return}
                self.failed("本机服务启动超时。请退出 GPTBot，检查数据目录和本机权限。")
            }
        }catch{failed(error.localizedDescription)}
    }
    func failed(_ message:String){
        if didShowError{return}
        didShowError=true
        splash.stringValue="无法启动，请检查数据目录后重新打开 GPTBot"
        alert("GPTBot 启动失败",message)
    }
    func alert(_ title:String,_ body:String){
        let dialog=NSAlert()
        dialog.messageText=title
        dialog.informativeText=body
        dialog.addButton(withTitle:"好")
        dialog.runModal()
    }
    func folderPanel(_ done:@escaping (URL?)->Void){
        let p=NSOpenPanel()
        p.canChooseFiles=false
        p.canChooseDirectories=true
        p.allowsMultipleSelection=false
        p.beginSheetModal(for:window){response in done(response == .OK ? p.url:nil)}
    }
    func local(_ url:URL?)->Bool{
        guard let url=url,let info=info else{return false}
        return url.host=="127.0.0.1" && url.scheme=="http" && url.port==info.port
    }
    func event(_ name:String,_ value:String){
        guard local(web.url) else{return}
        web.callAsyncJavaScript("window.dispatchEvent(new CustomEvent(name,{detail:value}))",arguments:["name":name,"value":value],in:nil,in:.page,completionHandler:nil)
    }
    func userContentController(_ userContentController:WKUserContentController,didReceive message:WKScriptMessage){
        guard message.frameInfo.isMainFrame,local(message.frameInfo.request.url),let cmd=message.body as? String else{return}
        if cmd=="folder"{folderPanel{url in if let url=url{self.event("swarm-folder",url.path)}}}
        if cmd=="setup",let path=info?.setup,
            URL(fileURLWithPath:path).lastPathComponent=="owner-setup.txt",
            let code=try? String(contentsOfFile:path,encoding:.utf8) {
            event("swarm-setup",code.trimmingCharacters(in:.whitespacesAndNewlines))
        }
    }
    func applicationShouldTerminateAfterLastWindowClosed(_ sender:NSApplication)->Bool{true}
    func windowWillClose(_ note:Notification){
        if note.object as? NSWindow === window {windowChannel?.stop()}
    }
    func applicationWillTerminate(_ note:Notification){
        quitting=true
        recording.inbox.clear()
        windowChannel?.stop()
        if let proc=server,proc.isRunning {proc.terminate()}
    }
    func webView(_ webView:WKWebView,didFinish navigation:WKNavigation!){splash.isHidden=true}
    func webView(_ webView:WKWebView,decidePolicyFor navigationAction:WKNavigationAction,decisionHandler:@escaping (WKNavigationActionPolicy)->Void){
        let url=navigationAction.request.url
        if navigationAction.shouldPerformDownload && local(webView.url) && url?.scheme=="blob"{decisionHandler(.download);return}
        if local(url){decisionHandler(.allow);return}
        if let url=url,navigationAction.navigationType == .linkActivated,["http","https"].contains(url.scheme ?? ""){
            NSWorkspace.shared.open(url)
        }
        decisionHandler(.cancel)
    }
    func webView(_ webView:WKWebView,navigationAction:WKNavigationAction,didBecome download:WKDownload){download.delegate=self}
    func webView(_ webView:WKWebView,navigationResponse:WKNavigationResponse,didBecome download:WKDownload){download.delegate=self}
    func download(_ download:WKDownload,decideDestinationUsing response:URLResponse,suggestedFilename:String,completionHandler:@escaping (URL?)->Void){
        let panel=NSSavePanel()
        panel.nameFieldStringValue=(suggestedFilename as NSString).lastPathComponent
        panel.canCreateDirectories=true
        panel.beginSheetModal(for:window){response in
            if response == .OK,let url=panel.url{
                self.downloads[ObjectIdentifier(download)]=url
                let tmp=FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
                completionHandler(tmp)
                self.temporary[ObjectIdentifier(download)]=tmp
            }else{completionHandler(nil)}
        }
    }
    var temporary=[ObjectIdentifier:URL]()
    func downloadDidFinish(_ download:WKDownload){
        let key=ObjectIdentifier(download)
        guard let from=temporary.removeValue(forKey:key),let to=downloads.removeValue(forKey:key) else{return}
        do{
            if FileManager.default.fileExists(atPath:to.path){_=try FileManager.default.replaceItemAt(to,withItemAt:from)}
            else{try FileManager.default.moveItem(at:from,to:to)}
        }catch{alert("保存失败",error.localizedDescription)}
    }
    func download(_ download:WKDownload,didFailWithError error:Error,resumeData:Data?){
        let key=ObjectIdentifier(download)
        downloads.removeValue(forKey:key)
        if let tmp=temporary.removeValue(forKey:key){try? FileManager.default.removeItem(at:tmp)}
        if (error as NSError).code != NSURLErrorCancelled{alert("下载失败",error.localizedDescription)}
    }
    func webView(_ webView:WKWebView,runOpenPanelWith parameters:WKOpenPanelParameters,initiatedByFrame frame:WKFrameInfo,completionHandler:@escaping ([URL]?)->Void){
        guard local(webView.url) else{completionHandler(nil);return}
        let p=NSOpenPanel()
        p.canChooseDirectories=parameters.allowsDirectories
        p.canChooseFiles = !parameters.allowsDirectories
        p.allowsMultipleSelection=parameters.allowsMultipleSelection
        p.beginSheetModal(for:window){result in completionHandler(result == .OK ? p.urls:nil)}
    }
    func webView(_ webView:WKWebView,runJavaScriptConfirmPanelWithMessage message:String,initiatedByFrame frame:WKFrameInfo,completionHandler:@escaping (Bool)->Void){
        let a=NSAlert()
        a.messageText=message
        a.addButton(withTitle:"继续")
        a.addButton(withTitle:"取消")
        a.beginSheetModal(for:window){response in completionHandler(response == .alertFirstButtonReturn)}
    }
}
let app=NSApplication.shared
let delegate=App()
app.setActivationPolicy(.regular)
app.delegate=delegate
app.run()
