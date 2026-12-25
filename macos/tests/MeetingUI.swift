// Exercises the production Vue build, native inbox, WebKit audio and downloads.
// Captures only its own temporary test page. No access to other windows.
import Cocoa
import WebKit

@MainActor final class FixtureDownloads: NSObject, WKDownloadDelegate, WKNavigationDelegate {
    let directory: URL
    var saved = Set<String>()
    var cuts = 0
    var finished = 0
    var pending = Set<ObjectIdentifier>()
    init(_ path: String) { directory = URL(fileURLWithPath: path, isDirectory: true) }
    func webView(_ web: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        if action.shouldPerformDownload && action.request.url?.scheme == "blob" {
            decisionHandler(.download)
        } else { decisionHandler(.allow) }
    }
    func webView(_ web: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) {
        download.delegate = self
    }
    func download(_ download: WKDownload, decideDestinationUsing response: URLResponse,
                  suggestedFilename: String, completionHandler: @escaping (URL?) -> Void) {
        let ext = (suggestedFilename as NSString).pathExtension
        if ["wav","m4a"].contains(ext) {
            cuts += 1
            print("audio",cuts,suggestedFilename)
            pending.insert(ObjectIdentifier(download))
            completionHandler(directory.appendingPathComponent("cut-\(cuts)." + ext))
            return
        }
        guard ["pptx","xlsx","docx"].contains(ext) else { completionHandler(nil); return }
        completionHandler(directory.appendingPathComponent("meeting." + ext))
        saved.insert(ext)
    }
    func downloadDidFinish(_ download: WKDownload) {
        if pending.remove(ObjectIdentifier(download)) != nil { finished += 1 }
    }
}

@main @MainActor struct MeetingUI {
    struct Input: Decodable {
        let port: Int, small: Bool, layout: Bool, clips:Bool, voices:Bool
        let username: String, password: String, sample: String, folder: String, previews: String, downloads: String
    }
    static func main() {
        let app=NSApplication.shared
        app.setActivationPolicy(.accessory)
        setbuf(stdout,nil)
        Task { @MainActor in
            do {
                let test=try JSONDecoder().decode(Input.self,from:FileHandle.standardInput.readDataToEndOfFile())
                try await exercise(test)
                print("PASS MeetingUI")
                app.terminate(nil)
            } catch {
                print("FAIL WebKit", (error as NSError).localizedDescription)
                exit(1)
            }
        }
        DispatchQueue.main.asyncAfter(deadline:.now()+230){ exit(2) }
        app.run()
    }

    static func exercise(_ test:Input) async throws {
        let origin=URL(string:"http://127.0.0.1:\(test.port)/")!
        let host=MeetingHost()
        host.dataRoot=URL(fileURLWithPath:test.folder,isDirectory:true)
        host.allowed={ u in u?.host==origin.host && u?.port==origin.port && u?.scheme=="http" }
        let downloads=FixtureDownloads(test.downloads)
        let cfg=WKWebViewConfiguration()
        cfg.websiteDataStore = .nonPersistent()
        cfg.userContentController.addScriptMessageHandler(host,contentWorld:.page,name:"meeting")
        let web=MeetingWebView(frame:.zero,configuration:cfg)
        web.enableRecordingDrops(host)
        web.navigationDelegate=downloads
        let window=NSWindow(contentRect:NSRect(x:32,y:50,width:test.small ? 680:1180,height:test.small ? 540:778),
                            styleMask:[.titled,.resizable],backing:.buffered,defer:false)
        window.contentView=web
        window.title="GPTBot · 会议助手验收"
        host.window=window
        host.notify={web.evaluateJavaScript("window.dispatchEvent(new Event('swarm-audio'))")}
        window.orderFront(nil)
        defer { window.orderOut(nil) }
        web.load(URLRequest(url:origin))
        for _ in 0..<120{
            if !web.isLoading && web.url==origin {break}
            try await Task.sleep(nanoseconds:100_000_000)
        }
        guard web.url==origin else {throw CocoaError(.fileReadNoSuchFile)}
        func snap(_ name:String) async throws{
            try await Task.sleep(nanoseconds:200_000_000)
            let cfg=WKSnapshotConfiguration()
            cfg.afterScreenUpdates=true
            cfg.snapshotWidth=NSNumber(value:Int(web.bounds.width))
            let img=try await web.takeSnapshot(configuration:cfg)
            let data=NSBitmapImageRep(data:img.tiffRepresentation!)!.representation(using:.png,properties:[:])!
            try data.write(to:URL(fileURLWithPath:test.previews).appendingPathComponent(name+".png"))
        }
        func js(_ script:String,_ args:[String:Any]=[:]) async throws{
            let prefix="""
            const q=s=>document.querySelector(s), all=s=>Array.from(document.querySelectorAll(s));
            const put=(el,value,event='input')=>{el.value=value;el.dispatchEvent(new Event(event,{bubbles:true}))}
            const wait=async (fn,label)=>{
              for(let n=0;n<(label==='cited minutes'?1200:250);n++){
                if(fn()){await new Promise(r=>setTimeout(r,70));if(fn())return}
                if(q('.mt-issue'))throw new Error('UI '+q('.mt-issue').textContent)
                await new Promise(r=>setTimeout(r,125))
              }
              throw new Error('timeout '+label)
            }
            const check=()=>{
              const overflow=all('.mt-frame,.mt-footer,.mt-head,.mt-hero,.me-editor,.me-title,.me-timeline,.me-choose,.me-custom,.me-range,.mc-bar,.mw,.mr,.toolbar,.mt-main,.vc,.vc-table,.vc-row,.me-group-title,.me-section-top').filter(x=>x.scrollWidth>x.clientWidth+3)
              if(overflow.length)throw new Error('layout width '+overflow.map(x=>x.className+' '+x.clientWidth+' / '+x.scrollWidth))
              const box=q('dialog.mtg[open]')?.getBoundingClientRect()
              const footer=q('.mt-footer')?.getBoundingClientRect()
              if(footer&&box&&footer.bottom>box.bottom+2)throw new Error('clipped actions')
              if(q('.mr-tabs')?.clientHeight>85)throw new Error('excess space above notes')
            }
            """
            do {
                try await withCheckedThrowingContinuation { (done:CheckedContinuation<Void,Error>) in
                    web.callAsyncJavaScript(prefix+"\n"+script,arguments:args,in:nil,in:.page) {
                        done.resume(with:$0.map{_ in ()})
                    }
                }
            } catch {
                let info=(error as NSError).userInfo
                print("UI error",info["WKJavaScriptExceptionMessage"] ?? "failed",
                    (info["WKJavaScriptExceptionLineNumber"] ?? ""))
                try? await snap("failure")
                throw error
            }
        }
        try await js("""
        await wait(()=>q('input[autocomplete=current-password]'),'login')
        put(q('input[autocomplete=username]'),user)
        put(q('input[autocomplete=current-password]'),pass)
        q('.login-action').click()
        const room=()=>all('button.room').find(b=>b.textContent.includes('产品讨论组'))
        await wait(()=>q('.meeting-entry:not(:disabled)'),'chat')
        if(q('.roomname h1')?.textContent!=='产品讨论组'){
          if(!room())q('[aria-label=打开群聊列表]')?.click()
          await wait(room,'room')
          room().click()
        }
        await wait(()=>q('.roomname h1')?.textContent==='产品讨论组'&&q('.meeting-entry:not(:disabled)'),'meeting entry')
        new MutationObserver(()=>{const a=q('audio');if(a)a.muted=true}).observe(document.body,{childList:true,subtree:true})
        check()
        """,["user":test.username,"pass":test.password])
        try await snap("chat")
        try await js("""
        const problems = []
        const files=(...names)=>{
          const data = new DataTransfer()
          for(const name of names) data.items.add(new File([new Uint8Array([0,0,0,24,102,116,121,112])], name))
          return data
        }
        const drop=(where,name)=>{
          const event=new Event('drop',{bubbles:true,cancelable:true})
          Object.defineProperty(event,'dataTransfer',{value:files(name)})
          q(where).dispatchEvent(event)
        }
        const get = window.fetch
        let release
        window.fetch = async (...args)=>{
          const response = await get(...args)
          if(String(args[0]).endsWith('/meetings') && !release) {
            await new Promise(resolve=>{release = resolve})
          }
          return response
        }
        drop('main','第一段.m4a')
        await wait(()=>release && q('dialog.mtg[open]'),'delayed list')
        drop('dialog.mtg','第二段.m4a')
        release()
        window.fetch=get
        await new Promise(r=>setTimeout(r,200))
        if(q('.mt-file b')?.textContent!=='第二段.m4a')problems.push('stale offer')
        q('button[aria-label=关闭会议助手]').click()
        await wait(()=>!q('dialog.mtg[open]'),'close')
        const picker=q('input[type=file][multiple]:not([accept]):not([webkitdirectory])')
        for(const selection of [['原始录音.m4a'], ['原始录音.m4a','文稿.txt']]){
          picker.files=files(...selection).files
          picker.dispatchEvent(new Event('change',{bubbles:true}))
          await new Promise(r=>setTimeout(r,150))
          if(q('dialog.mtg[open]')||!q('.filetray.staged,.uploading')){
            problems.push('explicit attachments '+selection.length)
            q('button[aria-label=关闭会议助手]')?.click()
            await new Promise(r=>setTimeout(r,70))
            continue
          }
          await wait(()=>!q('.uploading')&&all('.filetray.staged .fileitem').length===selection.length,'attachments')
          for (const name of selection){
            const remove=q('.filetray.staged button[aria-label="移除 '+name+'"]')
            remove.click()
            await wait(()=>!remove.isConnected,'remove attachment')
          }
        }
        if(problems.length)throw new Error(problems.join(', '))
        """)
        print("PASS last selection retained, single and mixed attachments preserved")
        try await js("""
        q('.meeting-entry').click()
        await wait(()=>q('dialog.mtg[open] .mt-hero'),'import panel')
        check()
        """)
        try await snap("import")
        print("PASS login and import panel")
        host.offer([URL(fileURLWithPath:test.sample)])
        try await js("""
        await wait(()=>q('.mt-file'),'Finder offer')
        check()
        """)
        try await snap("selected")
        try await js("""
        if(!q('.mt-hero .mt-primary'))throw new Error('selection missing')
        q('.mt-hero .mt-primary').click()
        await wait(()=>q('.mt-process')||q('.me-editor'),'transfer')
        """)
        try await snap("processing")
        try await js("""
        await wait(()=>q('.me-editor'),'transcription')
        if(all('.me-group').length!==4||all('.me-turn').length<6)throw new Error('grouping')
        check()
        q('.me-group .mt-text').click()
        await wait(()=>q('audio')?.readyState>=2,'clip')
        if(!q('audio').paused)await wait(()=>q('audio')?.currentTime>0,'playback')
        if(q('audio').paused)throw new Error('autoplay blocked')
        """)
        print("PASS selected M4A, 4 groups, real clip playback")
        try await snap("listen")
        try await js("""
        q('.mt-player button').click()
        const labels=[['林悦','产品经理'],['陈宇','后端研发'],['周晴','测试工程师'],['赵晨','前端研发']]
        all('.me-group').forEach((group,i)=>group.querySelectorAll('input').forEach((input,j)=>put(input,labels[i][j])))
        const sample=['今天确认导出功能的上线安排。我们决定本周五上线。周四下班前我负责完成产品验收。','后端接口已经联调完毕，周三我会整理核对清单。','如果旧数据缺少日期，就先留空，不能随意补日期。','周四上午我来完成回归测试，覆盖大文件和空值。','预算还没有定下来，我们下次再讨论。','我负责导出按钮与状态提示。','页面加载时要防止重复点击。','目前前端已完成主要功能。','验收要特别注意列的顺序。','发布前还需要确认灰度名单。']
        all('.me-turn textarea').forEach((input,i)=>put(input,sample[i]||'待复核'))
        q('.me-scroll').scrollTo(0,0)
        await wait(()=>!q('.mt-footer .mt-primary').disabled,'annotation')
        check()
        """)
        try await snap("review")
        if test.voices {
            try await js("""
            q('.me-tick input').click()
            q('.me-calibrate').click()
            await wait(()=>all('[data-voice]').length===4,'original groups')
            if(!q('.vc .mt-primary').disabled)throw new Error('missing sample guard')
            q('.vc-listen').click()
            await wait(()=>q('audio')?.readyState>=2,'sample preview')
            q('.mt-player button').click()
            for(const id of [1,2])q('[data-voice="'+id+'"] input').click()
            await wait(()=>!q('.vc .mt-primary').disabled,'two references')
            check()
            """)
            try await snap("voices")
            for attempt in 0...1 {
                try await js("""
                q('.vc .mt-primary').click()
                await wait(()=>all('.vc select').length===2,'acoustic matches')
                if(all('.vc select').some(s=>s.value!=='-2'))throw new Error('lost custom labels')
                put(q('[data-voice="3"] select'),'0','change')
                put(q('[data-voice="4"] select'),'-1','change')
                await wait(()=>q('[data-voice="3"] select.uncertain'),'edited preview')
                check()
                """)
                try await snap("matches")
                try await js("""
                q('.vc .mt-primary').click()
                await wait(()=>q('.me-undo')&&all('.me-group.special').length===2,'draft')
                if(!q('.me-tick input').checked||!q('.me-turn textarea').value.startsWith('今天确认'))throw new Error('draft lost')
                if(q('.me-section-top h3 small').textContent!=='2')throw new Error('review counted as people')
                check()
                """)
                if attempt == 0 {
                    try await js("""
                    q('.me-undo').click()
                    await wait(()=>q('.me-calibrate')&&all('.me-group.special').length===0,'undo')
                    if(all('.me-fields input')[4].value!=='周晴'||!q('.me-tick input').checked)throw new Error('undo lost edits')
                    q('.me-calibrate').click()
                    await wait(()=>all('[data-voice]').length===4,'open again')
                    for(const id of [1,2])q('[data-voice="'+id+'"] input').click()
                    await wait(()=>!q('.vc .mt-primary').disabled,'pick again')
                    """)
                }
            }
            try await js("""
            q('.me-tick input').click()
            q('.me-pending').click()
            await wait(()=>q('.me-filters select').value!=='0'&&!q('.mc-bar'),'filter uncertain turns')
            if(!all('.me-turn').length||all('.me-turn select').some(s=>s.selectedOptions[0].textContent!=='待确认'))throw new Error('review filter')
            check()
            """)
            try await snap("pending")
            try await js("""
            q('.mt-footer .mt-btn').click()
            await wait(()=>!q('.me-undo')&&q('.me-calibrate:not(:disabled)'),'save local edits')
            q('.mt-footer .mt-primary').click()
            await wait(()=>q('.mw-layout'),'confirm')
            const list=q('.mw-list')
            if(list.querySelectorAll('input:checked').length!==2||list.textContent.includes('背景声音')||list.textContent.includes('待确认'))throw new Error('unsafe minutes scope')
            check()
            """)
            try await snap("scope")
            print("PASS voice samples, preview, undo, review filter, save and restricted scope")
            return
        }
        if test.clips {
            func saved(_ n:Int) async throws {
                for _ in 0..<100 {
                    if downloads.finished == n {return}
                    try await Task.sleep(nanoseconds:100_000_000)
                }
                print("FAIL expected", n, "saved audio files, got", downloads.finished)
                throw CocoaError(.fileNoSuchFile)
            }
            try await js("""
            q('[data-turn="3"] input[type=checkbox]').click()
            await wait(()=>q('.mc-save')?.textContent.includes('下载片段'),'single selection')
            put(q('.mc-format'),'wav','change')
            q('.mc-save').click()
            """)
            try await saved(1)
            try await js("""
            q('[data-turn="1"] input[type=checkbox]').click()
            put(q('.me-find input'),'后端')
            await wait(()=>q('.mc-info small')?.textContent.includes('筛选外 2'),'outside filter')
            q('.me-only').click()
            await wait(()=>all('.me-turn').length===2,'only checked')
            q('.me-only').click()
            put(q('.me-find input'),'')
            await wait(()=>all('.me-turn').length>5,'reset search')
            if(!q('.mc-save').textContent.includes('合并下载'))throw new Error('missing merge action')
            put(q('.mc-format'),'m4a','change')
            q('.mt-footer .mt-btn').click()
            await wait(()=>q('.mt-footer .mt-btn').disabled && !q('.mt-footer .mt-primary').disabled,'save edits')
            if(all('.me-turn input:checked').length!==2)throw new Error('lost selection on save')
            q('.mc-play').click()
            await wait(()=>q('audio')?.readyState>=2 && q('audio').currentTime>0,'preview selected audio')
            check()
            """)
            try await snap("clip-preview")
            try await js("""
            q('.mc-play').click()
            await wait(()=>!q('audio'),'preview stop')
            q('.me-scroll').scrollTop=0
            check()
            """)
            try await snap("clips")
            try await js("q('.mc-save').click()")
            try await saved(2)
            try await js("""
            q('.mc-clear').click()
            await wait(()=>!q('.mc-bar'),'clear clip selection')
            q('.me-trim').click()
            await wait(()=>q('.me-custom input'),'open time editor')
            const span=(a,b)=>{
              const inputs=all('.me-custom input')
              put(inputs[0],a);put(inputs[1],b)
              q('.me-custom button[type=submit]').click()
            }
            span('04','00:03')
            await wait(()=>q('.me-custom .invalid'),'reject invalid range')
            check()
            span('00:03','00:04.237')
            await wait(()=>q('.me-range'),'first manual cut')
            q('.me-trim').click()
            await wait(()=>q('.me-custom input'),'second entry')
            span('0.2','1.055')
            await wait(()=>all('.me-range').length===2,'second cut')
            q('.me-trim').click()
            await wait(()=>q('.me-custom input'),'third entry')
            check()
            span('0.55','1.2')
            await wait(()=>q('.mc-info b')?.textContent.includes('00:02.237'),'merged duration')
            if(!q('.mc-info small').textContent.includes('重叠'))throw new Error('no overlap indication')
            put(q('.mc-format'),'wav','change')
            check()
            """)
            try await snap("ranges")
            try await js("q('.mc-save').click()")
            try await saved(3)
            try await js("""
            q('.mt-head .mt-btn').click()
            await wait(()=>all('.mt-open').length===2,'meetings')
            """)
            try await snap("history")
            try await js("""
            q('.mt-multi').click()
            await wait(()=>q('.mt-order'),'multi file mode')
            const first=all('.mt-open').find(b=>b.textContent.includes('上午访谈'))
            const second=all('.mt-open').find(b=>b!==first)
            first.click();second.click()
            await wait(()=>q('.mc-info b')?.textContent.includes('2 份'),'two recordings')
            if(first.querySelector('.mt-order').textContent!=='1')throw new Error('wrong order')
            if(q('[aria-label=删除录音]'))throw new Error('delete not hidden')
            put(q('.mc-format'),'wav','change')
            check()
            """)
            try await snap("whole")
            try await js("q('.mc-save').click()")
            try await saved(4)
            print("PASS local clip selection, preview, manual times and library joins")
            return
        }
        try await js("""
        q('.me-group .me-action').click()
        await wait(()=>q('.me-fields select'),'merge options')
        q('.mt-footer .mt-primary').click()
        await Promise.resolve()
        const fields = all('.me-title input,.me-fields input,.me-fields select,.me-turn textarea,.me-turn select,.me-action')
        if(!fields.length || fields.some(el=>!el.matches(':disabled')))throw new Error('editing during save')
        await wait(()=>q('.mw-layout'),'confirm')
        const lists=all('.mw-list')
        lists[0].querySelectorAll('input')[3].click()
        lists[1].querySelectorAll('input')[0].click()
        lists[1].querySelectorAll('input')[1].click()
        put(q('.mw-ask textarea'),'请整理上线决定、负责人、交付时间和需要跟进的问题。')
        await wait(()=>!q('.mt-footer .mt-primary').disabled,'writers')
        if(all('.mw-list label.active').length!==5)throw new Error('independent selection')
        check()
        """)
        try await snap("writers")
        print("PASS annotation and 3 chosen voices, 2 writers")
        if test.layout {return}
        try await js("""
        q('.mt-footer .mt-primary').click()
        await wait(()=>q('.mr-tabs'),'generate')
        """)
        try await snap("writing")
        try await js("""
        await wait(()=>q('.mr-actions-group')&&all('.mr-tabs button').length===2&&!q('.mr-tabs .mt-spin'),'cited minutes')
        if(q('.mr-scroll').textContent.includes('导出按钮'))throw new Error('scope')
        check()
        """)
        try await snap("result")
        try await js("q('.mr-actions-group').scrollIntoView({block:'start'})")
        try await snap("actions")
        try await js("""
        q('.mr-scroll').scrollTop=0
        q('.mr-ref').click()
        await wait(()=>q('.mr-quote')&&q('audio')?.readyState>=2,'evidence')
        q('.mt-player button').click()
        for(const b of all('.mr-export button')){
          b.click()
          await new Promise(r=>setTimeout(r,650))
          await wait(()=>!b.disabled,'download')
        }
        """)
        for _ in 0..<35 {
            if downloads.saved.count==3{break}
            try await Task.sleep(nanoseconds:130_000_000)
        }
        guard downloads.saved.count==3 else {
            print("download types",downloads.saved)
            throw CocoaError(.fileNoSuchFile)
        }
        try await js("""
        q('.mr-action button').click()
        await wait(()=>q('textarea[aria-label=消息]')?.value.includes('待办')&&!q('dialog.mtg[open]'),'task draft')
        if(q('.send.stop')||!q('.meeting-link'))throw new Error('unexpected dispatch')
        """)
        try await snap("draft")
        try await js("""
        q('.meeting-link').click()
        await wait(()=>q('.mr-ref'),'reopen')
        q('.mt-head .mt-btn').click()
        await wait(()=>q('.mt-row'),'library')
        check()
        """)
        try await snap("history")
        print("PASS Codex notes, evidence, Word, Excel, PPT, draft, history")
    }
}
