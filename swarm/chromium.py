"""An isolated Chromium process over inherited pipes, never the desktop profile.

Network is closed in Chrome. Only intercepted requests for an authorized page
are served through the address-pinned transport below. No model-provided script,
selectors, local files, downloads, websockets, other targets or arbitrary RPCs.
"""

import asyncio
import base64
import json
import os
import shutil
import tempfile
from contextlib import suppress
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from .browser import access_url, permit, risk_target, safe_address

MAX_BYTES = 8 * 1024 * 1024
BROWSERS = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
)


def executable():
    for candidate in (*BROWSERS, shutil.which("google-chrome"), shutil.which("chromium")):
        if candidate and Path(candidate).is_file():
            return candidate
    raise ValueError("浏览器功能需要安装 Chrome、Chromium 或 Edge，请安装后重试")


class Chrome:
    def __init__(self, visible=False):
        self.visible = visible
        self.pending = {}
        self.seq = 0
        self.pages = {}
        self.tasks = set()
        self.proc = None

    async def __aenter__(self):
        program = executable()
        self.profile = tempfile.TemporaryDirectory(
            prefix="gptbot-chrome-", ignore_cleanup_errors=True
        )
        try:
            # No web-accessible debugging port, and no app or model credentials.
            self.proc = await asyncio.create_subprocess_exec(
                "/bin/sh",
                "-c",
                'exec "$@" 3<&0 4>&1 1>&2',
                "chrome",
                program,
                "--user-data-dir=" + self.profile.name,
                "--remote-debugging-pipe",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-background-networking",
                "--disable-sync",
                "--disable-extensions",
                "--disable-component-update",
                "--disable-quic",
                "--disable-breakpad",
                "--disable-features=MediaRouter,OptimizationHints,Translate",
                "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
                "--host-resolver-rules=MAP * ~NOTFOUND",
                "--proxy-server=http://127.0.0.1:1",
                "--proxy-bypass-list=<-loopback>",
                "--window-size=1280,880",
                *(["--no-startup-window"] if self.visible else ["--headless=new", "about:blank"]),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                limit=16 * 1024 * 1024,
                env={
                    k: v
                    for k, v in os.environ.items()
                    if k in {"HOME", "LANG", "TMPDIR", "USER", "PATH"}
                },
            )
            self.reader = asyncio.create_task(self._read())
            await self.call("Browser.getVersion")
            return self
        except BaseException:
            await self.__aexit__()
            raise

    async def __aexit__(self, *_):
        if self.proc:
            if self.proc.returncode is None:
                with suppress(Exception):
                    async with asyncio.timeout(2):
                        await self.call("Browser.close")
                        await self.proc.wait()
                if self.proc.returncode is None:
                    with suppress(ProcessLookupError):
                        self.proc.kill()
                await self.proc.wait()
            self.reader.cancel()
            tasks = list(self.tasks)
            for t in tasks:
                t.cancel()
            await asyncio.gather(self.reader, *tasks, return_exceptions=True)
        await asyncio.to_thread(self.profile.cleanup)

    async def _read(self):
        try:
            while True:
                packet = json.loads((await self.proc.stdout.readuntil(b"\0"))[:-1])
                if "id" in packet:
                    reply = self.pending.get(packet["id"])
                    if reply and not reply.done():
                        if "error" in packet:
                            reply.set_exception(ValueError("浏览器页面已变化或操作不可用"))
                        else:
                            reply.set_result(packet["result"])
                elif page := self.pages.get(packet.get("sessionId")):
                    method = packet.get("method")
                    if method == "Fetch.requestPaused":
                        task = asyncio.create_task(page.serve(packet["params"]))
                        self.tasks.add(task)
                        task.add_done_callback(self.tasks.discard)
                    elif method == "Page.loadEventFired":
                        page.loaded.set()
                    elif method == "Page.javascriptDialogOpening":
                        task = asyncio.create_task(page.dismiss())
                        self.tasks.add(task)
                        task.add_done_callback(self.tasks.discard)
        except OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, ValueError:
            pass
        finally:
            for f in self.pending.values():
                if not f.done():
                    f.set_exception(ValueError("独立浏览器已断开，请检查 Chrome 后重试"))

    async def call(self, method, session=None, **params):
        if self.reader.done():
            raise ValueError("浏览器已关闭")
        self.seq += 1
        key = self.seq
        msg = dict(id=key, method=method, params=params)
        if session:
            msg["sessionId"] = session
        fut = self.pending[key] = asyncio.get_running_loop().create_future()
        try:
            self.proc.stdin.write(json.dumps(msg).encode() + b"\0")
            return await asyncio.wait_for(fut, 22)
        finally:
            self.pending.pop(key, None)

    async def new_page(self, grant, active):
        context = (await self.call("Target.createBrowserContext", disposeOnDetach=True))[
            "browserContextId"
        ]
        await self.call("Browser.setDownloadBehavior", browserContextId=context, behavior="deny")
        target = (
            await self.call(
                "Target.createTarget", url="about:blank", browserContextId=context, newWindow=True
            )
        )["targetId"]
        session = (await self.call("Target.attachToTarget", targetId=target, flatten=True))[
            "sessionId"
        ]
        page = self.pages[session] = Page(self, session, context, grant, active)
        await page.call("Page.enable")
        await page.call("Network.enable")
        await page.call("Network.setBypassServiceWorker", bypass=True)
        await page.call("Network.setCacheDisabled", cacheDisabled=True)
        await page.call("Fetch.enable", patterns=[{"urlPattern": "*", "requestStage": "Request"}])
        return page


# These are the only DOM operations. They run in a separate JS world. A ticket
# refers to a specific live element and page, never just to an nth CSS match.
DOM = r"""(args=>{
 const clean=s=>String(s||'').replace(/\s+/g,' ').trim().slice(0,140);
 const secret=e=>/password|one-time|cc-|credit.card|passcode|otp|验证码|密码|密钥|token|secret/i.test(
  [e.type,e.autocomplete,e.name,e.id,e.placeholder,e.getAttribute("aria-label")].join(" "));
 const describe=e=>{
   const submit=e.form && (e.type==='submit'||e.type==='image');
   return {
    tag:e.tagName,type:e.type||'', label:clean(e.innerText||e.getAttribute('aria-label')||e.placeholder||e.name||e.title||e.alt||e.type),
    href:e.href||'', form:submit?e.formAction&&e.hasAttribute('formaction')?e.formAction:e.form.action:'',
    verb:submit?(e.getAttribute('formmethod')||e.form.method||'get').toUpperCase():'',
    private:secret(e)||!!(submit && [...e.form.elements].some(el=>secret(el)||el.type==='file')),
    disabled:!!e.disabled||!!e.readOnly, name:clean(e.name), id:clean(e.id),
    target:e.target || (submit?e.form.target:'') || ''
   };
 };
 const sensitive=[...document.querySelectorAll('input,textarea')].some(e=>secret(e)&&e.getClientRects().length);
 if(args.op==='read'){
   const controls=[...document.querySelectorAll('a[href],button,input:not([type=hidden]),textarea,[role=button],summary')].filter(
    e=>e.getClientRects().length && getComputedStyle(e).visibility!=='hidden').slice(0,100);
   const list=controls.map(e=>({e,description:describe(e)}));
   const prev=globalThis.__gptbot||{last:0};
   const refs=list.map(({e,description})=>{
     const old=prev.items?.find(item=>item.e===e && JSON.stringify(item.description)===JSON.stringify(description));
     return {e,description,ref:old?.ref||++prev.last};
   });
   globalThis.__gptbot={last:prev.last,items:refs};
   const text=(document.body?.innerText||'');
   return {url:location.href,title:clean(document.title),text:text.slice(args.offset,args.offset+10000),
     length:text.length,sensitive,controls:refs.map(x=>({ref:x.ref,...x.description}))};
 }
 if(args.op==='sensitive')return sensitive;
 const row=globalThis.__gptbot?.items.find(x=>x.ref===args.ref);
 if(!row||row.e.ownerDocument!==document||!row.e.isConnected||!row.e.getClientRects().length||
    location.href!==args.url||JSON.stringify(describe(row.e))!==JSON.stringify(args.desc))return false;
 const e=row.e;
 if(args.op==='click'){
    e.scrollIntoView({block:"center"});
    e.click();
 }else if(args.op==='fill'){
    e.focus();
    e.value=args.text;
    e.dispatchEvent(new Event('input',{bubbles:true}));
    e.dispatchEvent(new Event('change',{bubbles:true}));
 }else return false;
 return true;
})"""


class Page:
    def __init__(self, chrome, session, context, grant, active):
        self.chrome, self.session, self.context, self.grant, self.active = (
            chrome,
            session,
            context,
            grant,
            active,
        )
        self.loaded = asyncio.Event()
        self.error = ""
        self.snapshot = {}
        self.write = None
        self.manual = False
        self.closed = False
        self.remaining = 250
        self.budget = 48 * 1024 * 1024
        self.slots = asyncio.Semaphore(10)
        self.generation = 0

    async def close(self):
        self.closed = True
        self.chrome.pages.pop(self.session, None)
        with suppress(Exception):
            await self.chrome.call("Target.disposeBrowserContext", browserContextId=self.context)

    async def call(self, method, **params):
        return await self.chrome.call(method, self.session, **params)

    async def dismiss(self):
        with suppress(Exception):
            await self.call("Page.handleJavaScriptDialog", accept=False)

    async def serve(self, event):
        rid = event["requestId"]
        doc = event["resourceType"] == "Document"
        try:
            async with self.slots, asyncio.timeout(17):
                status, headers, body = await self.fetch(event)
                await self.call(
                    "Fetch.fulfillRequest",
                    requestId=rid,
                    responseCode=status,
                    responseHeaders=headers,
                    body=base64.b64encode(body).decode(),
                )
        except Exception as exc:
            if doc:
                self.error = (
                    str(exc)
                    if type(exc) is ValueError
                    and str(exc).startswith(("网站", "不允许", "已阻止", "网页"))
                    else "网页加载失败，请检查授权网站及网络"
                )
                self.loaded.set()
            with suppress(Exception):
                await self.call("Fetch.failRequest", requestId=rid, errorReason="BlockedByClient")

    async def fetch(self, event):
        request = event["request"]
        url = request["url"]
        site = access_url(self.grant, url)
        parts = urlsplit(url)
        method = request["method"]
        if self.closed or not await self.active():
            raise ValueError("已阻止过期请求")
        if self.remaining <= 0 or self.budget <= 0:
            raise ValueError("网页请求量超过本轮上限")
        self.remaining -= 1
        if event["resourceType"] not in {
            "Document",
            "XHR",
            "Fetch",
            "Image",
            "Font",
            "Stylesheet",
            "Script",
            "Manifest",
            "Other",
        }:
            raise ValueError("已阻止不支持的网页资源")
        if method not in ("GET", "HEAD"):
            if method != "POST" or not (
                self.manual or self.write == (site, parts.path, parts.query)
            ):
                raise ValueError("已阻止未经批准的网页提交")
            self.write = None
        if not self.manual and risk_target(url):
            raise ValueError("已阻止高风险网页操作")
        headers = {
            k.lower(): v
            for k, v in request["headers"].items()
            if k.lower()
            in {
                "accept",
                "accept-language",
                "content-type",
                "user-agent",
                "origin",
                "referer",
                "cache-control",
                "x-requested-with",
                "x-csrf-token",
                "x-xsrf-token",
            }
        }
        if "multipart/" in headers.get("content-type", "").lower():
            raise ValueError("已阻止网站文件上传")
        if "referer" in headers and not headers["referer"].startswith(site + "/"):
            del headers["referer"]
        cookies = await self.call("Network.getCookies", urls=[url])
        if cookies["cookies"]:
            headers["cookie"] = "; ".join(c["name"] + "=" + c["value"] for c in cookies["cookies"])
        body = request.get("postData", "").encode()
        if len(body) > 65536:
            raise ValueError("网页提交内容过长")
        if method == "POST" and request.get("hasPostData") and "postData" not in request:
            raise ValueError("已阻止不支持的提交内容")
        port = parts.port or (443 if parts.scheme == "https" else 80)
        address = await safe_address(parts.hostname, port)
        headers["host"] = parts.netloc
        headers["accept-encoding"] = "identity"
        dest = httpx.URL(url).copy_with(host=address)
        outgoing = httpx.Request(
            method, dest, headers=headers, content=body, extensions={"sni_hostname": parts.hostname}
        )
        if self.closed or not await self.active():
            raise ValueError("已阻止失效访问")
        async with httpx.AsyncClient(trust_env=False, timeout=14) as transport:
            response = await transport.send(outgoing, stream=True)
            try:
                if "attachment" in response.headers.get("content-disposition", "").lower():
                    raise ValueError("已阻止网站下载")
                output = bytearray()
                async for part in response.aiter_raw():
                    self.budget -= len(part)
                    if self.budget < 0 or len(output) + len(part) > MAX_BYTES:
                        raise ValueError("网页资源超过大小上限")
                    output.extend(part)
                result = [
                    dict(name=k, value=v)
                    for k, v in response.headers.multi_items()
                    if k
                    not in {
                        "transfer-encoding",
                        "connection",
                        "content-length",
                        "alt-svc",
                        "report-to",
                        "nel",
                        "refresh",
                        "link",
                    }
                ]
                return response.status_code, result, output
            finally:
                await response.aclose()

    async def evaluate(self, **params):
        tree = (await self.call("Page.getFrameTree"))["frameTree"]["frame"]
        access_url(self.grant, tree["url"])
        world = await self.call(
            "Page.createIsolatedWorld", frameId=tree["id"], worldName="gptbot-controls"
        )
        data = await self.call(
            "Runtime.evaluate",
            expression=DOM + "(" + json.dumps(params) + ")",
            contextId=world["executionContextId"],
            returnByValue=True,
        )
        if "exceptionDetails" in data or "value" not in data.get("result", {}):
            raise ValueError("网页已变化，请重新读取")
        return data["result"]["value"]

    async def open(self, url):
        access_url(self.grant, url)
        if risk_target(url):
            raise ValueError("已阻止高风险网页操作")
        self.snapshot = {}
        self.error = ""
        self.loaded.clear()
        result = await self.call("Page.navigate", url=url)
        if result.get("errorText"):
            raise ValueError(self.error or "网页导航失败或跳转未获授权")
        if "loaderId" in result:
            await asyncio.wait_for(self.loaded.wait(), 20)
        if self.error:
            raise ValueError(self.error)
        return await self.read()

    async def read(self, offset=0):
        if not 0 <= offset <= 2_000_000:
            raise ValueError("网页读取位置无效")
        view = await self.evaluate(op="read", offset=offset)
        site = access_url(self.grant, view["url"])
        self.generation += 1
        self.snapshot = view
        safe = [
            dict(ref=c["ref"], label=c["label"], type=c["type"] or c["tag"])
            for c in view["controls"]
            if not c["private"] and not c["disabled"]
        ]
        more = offset + len(view["text"])
        return json.dumps(
            dict(
                site=site,
                title=view["title"],
                text=view["text"],
                next_offset=more if more < view["length"] else None,
                controls=safe,
                login_required=view["sensitive"],
            ),
            ensure_ascii=False,
        )

    async def screenshot(self):
        if await self.evaluate(op="sensitive"):
            raise ValueError("页面包含敏感输入框，已禁用截图")
        frame = await self.call("Page.captureScreenshot", format="jpeg", quality=72)
        if await self.evaluate(op="sensitive"):
            raise ValueError("敏感页面禁止截图")
        return base64.b64decode(frame["data"])

    async def plan(self, ref, text=None):
        view = self.snapshot
        item = next((c for c in view.get("controls", ()) if c["ref"] == ref), None)
        if not item or item["disabled"] or item["private"]:
            raise ValueError("控件不可用或涉及敏感信息，请重新读取页面或请求接管")
        desc = {k: v for k, v in item.items() if k != "ref"}
        if text is not None:
            if (
                item["type"] not in ("text", "search", "tel", "email", "url", "number", "textarea")
                or len(text) > 1000
            ):
                raise ValueError("只允许填写 1000 字以内的普通文本框")
            action = "fill"
        else:
            action = "submit" if item["form"] else "click"
            if item["type"] in ("file", "password", "reset", "image") or item["target"] not in (
                "",
                "_self",
            ):
                raise ValueError("禁止打开新窗口或操作受限控件")
        site = access_url(self.grant, view["url"])
        dest = item["form"] or item["href"] or view["url"]
        dest_site = access_url(self.grant, dest)
        if risk_target(dest):
            raise ValueError("已阻止高风险网页操作")
        if action == "submit" and (site != dest_site or item["verb"] not in ("GET", "POST")):
            raise ValueError("禁止跨站提交或使用非标准表单")
        scope = " ".join((item["label"], item["name"], item["id"], urlsplit(dest).path))
        policy = permit(self.grant, action, scope)
        return dict(
            action=action,
            policy=policy,
            ref=ref,
            text=text,
            desc=desc,
            url=view["url"],
            dest=dest,
            site=site,
            label=item["label"],
            generation=self.generation,
        )

    async def perform(self, op):
        if self.generation != op["generation"] or not await self.active():
            raise ValueError("页面或授权已变化，本次操作失效")
        if await self.plan(op["ref"], op["text"]) != op:
            raise ValueError("网页控件发生变化")
        self.generation += 1
        self.loaded.clear()
        self.error = ""
        dest = urlsplit(op["dest"])
        if op["action"] == "submit" and op["desc"]["verb"] == "POST":
            self.write = (access_url(self.grant, op["dest"]), dest.path, dest.query)
        try:
            ok = await self.evaluate(
                op="fill" if op["text"] is not None else "click",
                ref=op["ref"],
                text=op["text"],
                url=op["url"],
                desc=op["desc"],
            )
            if not ok:
                raise ValueError("目标控件已改变，未执行")
            if op["action"] == "submit" or op["desc"]["href"]:
                with suppress(TimeoutError):
                    await asyncio.wait_for(self.loaded.wait(), 5)
            else:
                await asyncio.sleep(0.15)
            if self.error:
                raise ValueError(self.error)
            return await self.read()
        finally:
            self.write = None
