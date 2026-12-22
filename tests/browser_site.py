"""A disposable origin. No traffic or user accounts outside this process."""

import asyncio
import secrets
from contextlib import asynccontextmanager


class TestSite:
    def __init__(self, count):
        self.count = count
        self.outstanding = self.peak = 0
        self.requests = []
        self.posts = []
        self.arrived = asyncio.Event()
        self.markers = {}

    async def handle(self, reader, writer):
        try:
            async with asyncio.timeout(40):
                head = (await reader.readuntil(b"\r\n\r\n")).decode("latin1").split("\r\n")
                method, path, _ = head[0].split(" ")
                headers = {
                    k.lower(): v.strip()
                    for k, v in (line.split(":", 1) for line in head[1:] if ":" in line)
                }
                data = (await reader.readexactly(int(headers.get("content-length", 0)))).decode()
                self.requests.append((method, path))
                status = "200 OK"
                extra = ""
                if path.startswith("/check/"):
                    key = path.split("/")[-1]
                    marker = self.markers[key] = secrets.token_hex(5)
                    self.outstanding += 1
                    self.peak = max(self.peak, self.outstanding)
                    if self.outstanding >= self.count:
                        self.arrived.set()
                    try:
                        await self.arrived.wait()
                    finally:
                        self.outstanding -= 1
                    extra = f"Set-Cookie: sample={marker}; Path=/; SameSite=Lax\r\n"
                    body = f"""<h1>隔离测试 {key}</h1><div id="badge"></div>
                    <script>const prior=localStorage.getItem("prior")||"empty";
                    localStorage.setItem("prior","{marker}");
                    document.getElementById("badge").innerText="编号 "+document.cookie+" 存储 "+prior;</script>
                    <form action="/done/{key}" method="POST"><button>登记测试</button><input name="note" placeholder="备注"></form>
                    <button onclick="document.getElementById('badge').innerText='已展开'">展开详情</button>
                    <button>删除账户</button>"""
                elif path.startswith("/done/"):
                    self.posts.append((path, headers.get("cookie", ""), data))
                    body = f"<h1>登记完成 {headers.get('cookie', '')}</h1>"
                elif path == "/sensitive":
                    body = "<input type=password value='credential'><input type=file>"
                elif path == "/jump":
                    status = "302 Found"
                    extra = "Location: http://localhost:12345/blocked\r\n"
                    body = "redirected"
                elif path == "/cross":
                    body = f'<h1>验收</h1><img src="{self.origin.replace("127.0.0.1", "localhost")}/leak"><script>fetch("/denied",{{method:"POST",body:"forbidden"}})</script>'
                else:
                    body = "<h1>完成</h1>"
                content = ('<!doctype html><meta charset="utf-8">' + body).encode()
                writer.write(
                    f"HTTP/1.1 {status}\r\nContent-Type: text/html; charset=utf-8\r\n{extra}Content-Length: {len(content)}\r\nConnection: close\r\n\r\n".encode()
                    + content
                )
                await writer.drain()
        except ConnectionError, TimeoutError, asyncio.IncompleteReadError:
            pass
        finally:
            writer.close()


@asynccontextmanager
async def test_site(count):
    site = TestSite(count)
    async with await asyncio.start_server(site.handle, "127.0.0.1", 0) as server:
        site.origin = "http://127.0.0.1:" + str(server.sockets[0].getsockname()[1])
        yield site
