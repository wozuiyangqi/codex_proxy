"""Short-lived loopback MCP transport for native Codex children. No external service."""

import asyncio
import json
import secrets
from contextlib import suppress

import h11

from .programs import MAVEN_CALL_SECONDS


class Bridge:
    def __init__(self, tools, call):
        self.tools = tools
        self.call = call
        self.url = None
        self.server = None
        self.tasks = set()
        self.endpoint = ("/" + secrets.token_urlsafe(32)).encode()
        self.limit = asyncio.Semaphore(16)

    async def __aenter__(self):
        self.server = await asyncio.start_server(self.handle, "127.0.0.1", 0)
        self.authority = f"127.0.0.1:{self.server.sockets[0].getsockname()[1]}"
        self.url = "http://" + self.authority + self.endpoint.decode()
        return self

    async def __aexit__(self, *_):
        self.server.close()
        tasks = list(self.tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await self.server.wait_closed()

    async def handle(self, reader, writer):
        task = asyncio.current_task()
        self.tasks.add(task)
        try:
            async with asyncio.timeout(225) as timer, self.limit:
                conn = h11.Connection(h11.SERVER)
                request = None
                body = bytearray()
                while True:
                    event = conn.next_event()
                    if event is h11.NEED_DATA:
                        data = await reader.read(65536)
                        if not data:
                            return
                        conn.receive_data(data)
                    elif isinstance(event, h11.Request):
                        request = event
                        headers = dict(request.headers)
                        if (
                            headers.get(b"host") != self.authority.encode()
                            or b"origin" in headers
                            or not secrets.compare_digest(request.target, self.endpoint)
                        ):
                            return await self.reply(writer, conn, 403)
                        if request.method != b"POST":
                            return await self.reply(writer, conn, 405)
                        if headers.get(b"content-type", b"").split(b";")[0] != b"application/json":
                            return await self.reply(writer, conn, 415)
                    elif isinstance(event, h11.Data):
                        body.extend(event.data)
                        if len(body) > 512 * 1024:
                            return await self.reply(writer, conn, 413)
                    elif isinstance(event, h11.EndOfMessage):
                        query = json.loads(body)
                        if not isinstance(query, dict):
                            return await self.reply(writer, conn, 400)
                        if "id" not in query:
                            return await self.reply(writer, conn, 202)
                        if query.get("method") == "tools/call" and (
                            isinstance(query.get("params"), dict)
                            and query["params"].get("name") == "swarm_maven"
                            and any(tool["name"] == "swarm_maven" for tool in self.tools)
                        ):
                            timer.reschedule(
                                asyncio.get_running_loop().time() + MAVEN_CALL_SECONDS + 10
                            )
                        response = await self.dispatch(query)
                        return await self.reply(writer, conn, 200, response)
                    else:
                        return
        except TimeoutError, ValueError, OSError, h11.ProtocolError:
            pass
        finally:
            self.tasks.discard(task)
            writer.close()
            with suppress(OSError):
                await writer.wait_closed()

    async def reply(self, writer, conn, status, data=None):
        body = json.dumps(data, ensure_ascii=False).encode() if data else b""
        headers = [
            ("Content-Type", "application/json"),
            ("Content-Length", str(len(body))),
            ("Connection", "close"),
        ]
        writer.write(conn.send(h11.Response(status_code=status, headers=headers)))
        if body:
            writer.write(conn.send(h11.Data(data=body)))
        writer.write(conn.send(h11.EndOfMessage()))
        await writer.drain()

    async def dispatch(self, req):
        method = req.get("method")
        params = req.get("params") or {}
        result = {"jsonrpc": "2.0", "id": req["id"]}
        if method == "initialize":
            version = params.get("protocolVersion")
            result["result"] = dict(
                protocolVersion=version
                if version in ("2025-03-26", "2025-06-18", "2025-11-25")
                else "2025-06-18",
                capabilities={"tools": {"listChanged": False}},
                serverInfo={"name": "swarm", "version": "1.0.0"},
            )
        elif method == "tools/list":
            result["result"] = {
                "tools": [
                    {
                        k: v
                        for k, v in t.items()
                        if k in ("name", "description", "inputSchema", "annotations")
                    }
                    for t in self.tools
                ]
            }
        elif method == "tools/call":
            try:
                result["result"] = await self.call(params)
            except Exception:
                result["result"] = {
                    "content": [{"type": "text", "text": "工具调用失败"}],
                    "isError": True,
                }
        elif method == "ping":
            result["result"] = {}
        else:
            result["error"] = {"code": -32601, "message": "Unknown method"}
        return result
