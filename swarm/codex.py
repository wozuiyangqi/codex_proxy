"""Small async client for Codex app-server's newline-delimited stdio protocol."""

import asyncio
import contextlib
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from .programs import MAVEN_CALL_SECONDS

MAX_NATIVE = 10


def system_proxies():
    """Finder launches do not normally inherit a shell's proxy variables."""
    if sys.platform == "darwin":
        try:
            from urllib.request import getproxies_macosx_sysconf

            return getproxies_macosx_sysconf()
        except ImportError, OSError:
            pass
    return {}


def connection_env(env):
    """Forward only an enabled local macOS proxy, never a guessed port or a remote URL."""
    if any(k.lower() in {"https_proxy", "http_proxy", "all_proxy"} for k in env):
        return env
    found = {}
    for scheme, url in system_proxies().items():
        if scheme not in ("http", "https") or not isinstance(url, str):
            continue
        try:
            parts = urlsplit(url)
            if (
                parts.scheme in ("http", "https")
                and parts.hostname in ("127.0.0.1", "::1", "localhost")
                and parts.port
                and parts.username is None
                and parts.path in ("", "/")
                and not parts.query
                and not parts.fragment
            ):
                found[scheme.upper() + "_PROXY"] = url
        except ValueError:
            continue
    if not found:
        return env
    bypass = ",".join(
        filter(None, [env.get("no_proxy"), env.get("NO_PROXY"), "127.0.0.1,localhost,::1"])
    )
    if "no_proxy" in env:
        found["no_proxy"] = bypass
    return env | found | {"NO_PROXY": bypass}


def executable():
    resolved = shutil.which("codex")
    if resolved and (shutil.which("node") or not Path(resolved).resolve().suffix == ".js"):
        return resolved
    for path in (
        "/opt/homebrew/lib/node_modules/@openai/codex/node_modules/@openai/codex-darwin-arm64/vendor/aarch64-apple-darwin/bin/codex",
        "/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex",
        "/Applications/Codex.app/Contents/Resources/codex",
        "/opt/homebrew/bin/codex",
        "/usr/local/bin/codex",
    ):
        if Path(path).is_file() and os.access(path, os.X_OK):
            return path
    raise FileNotFoundError("未找到 Codex CLI")


class CodexError(RuntimeError):
    pass


class Codex:
    def __init__(self, native_limit=3):
        if not 1 <= native_limit <= MAX_NATIVE:
            raise ValueError("原生并发数超出范围")
        self.native_limit = native_limit
        self.events = asyncio.Queue()
        self.pending = {}
        self.seq = 0
        self.proc = None
        self.reader = None
        self.tools = []
        self.on_tool = None
        self.tool_tasks = set()
        self.bridge_url = None
        self.bridge_writes = ()

    async def __aenter__(self):
        self.work = tempfile.TemporaryDirectory(prefix="swarm-chat-")
        # No application credentials or parent Codex session variables in the child.
        env = {
            k: v
            for k, v in os.environ.items()
            if k
            in {
                "PATH",
                "HOME",
                "USER",
                "LANG",
                "LC_ALL",
                "TMPDIR",
                "CODEX_HOME",
                "HTTP_PROXY",
                "HTTPS_PROXY",
                "ALL_PROXY",
                "NO_PROXY",
                "http_proxy",
                "https_proxy",
                "all_proxy",
                "no_proxy",
                "SSL_CERT_FILE",
            }
        }
        try:
            self.proc = await asyncio.create_subprocess_exec(
                executable(),
                "app-server",
                "--listen",
                "stdio://",
                "-c",
                'web_search="disabled"',
                "-c",
                "features.shell_tool=false",
                "-c",
                "features.apps=false",
                "-c",
                "features.shell_snapshot=false",
                "-c",
                "features.hooks=false",
                "-c",
                "features.unified_exec=false",
                "-c",
                "features.plugins=false",
                "-c",
                "mcp_servers={}",
                "-c",
                f"agents.max_concurrent_threads_per_session={self.native_limit}",
                "-c",
                "agents.max_depth=1",
                "-c",
                'model_provider="openai"',
                cwd=self.work.name,
                env=await asyncio.to_thread(connection_env, env),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                limit=16 * 1024 * 1024,
            )
            self.reader = asyncio.create_task(self._read())
            self.info = await self.rpc(
                "initialize",
                {
                    "clientInfo": {
                        "name": "swarm_local",
                        "title": "GPTBot",
                        "version": "0.1.0",
                    },
                    "capabilities": {"experimentalApi": True},
                },
            )
            await self._write({"method": "initialized"})
            account = (await self.rpc("account/read", {"refreshToken": False})).get("account") or {}
            if account.get("type") != "chatgpt":
                raise CodexError("需要本机 Codex 的 ChatGPT 登录，请运行 codex login")
            self.plan = account.get("planType")
            return self
        except BaseException:
            await self.close()
            raise

    async def __aexit__(self, *_):
        await self.close()

    async def close(self):
        self.on_tool = None
        tasks = list(self.tool_tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if self.proc and self.proc.returncode is None:
            self.proc.stdin.close()
            try:
                await asyncio.wait_for(self.proc.wait(), 3)
            except TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    self.proc.kill()
                await self.proc.wait()
        if self.reader:
            self.reader.cancel()
            await asyncio.gather(self.reader, return_exceptions=True)
        self.work.cleanup()

    async def _write(self, obj):
        self.proc.stdin.write((json.dumps(obj, ensure_ascii=False) + "\n").encode())
        await self.proc.stdin.drain()

    async def rpc(self, method, params, timeout=40):  # noqa: ASYNC109 - per-RPC deadlines
        self.seq += 1
        key = self.seq
        fut = self.pending[key] = asyncio.get_running_loop().create_future()
        try:
            await self._write({"method": method, "params": params, "id": key})
            return await asyncio.wait_for(fut, timeout)
        finally:
            self.pending.pop(key, None)

    async def _read(self):
        try:
            while line := await self.proc.stdout.readline():
                packet = json.loads(line)
                if "id" not in packet:
                    self.events.put_nowait((packet["method"], packet.get("params") or {}))
                elif packet.get("method") == "item/tool/call" and self.on_tool:
                    task = asyncio.create_task(self._tool(packet, self.on_tool))
                    self.tool_tasks.add(task)
                    task.add_done_callback(self.tool_tasks.discard)
                elif "method" in packet:
                    # No tools or permission escalations from a chat.
                    await self._write(
                        {
                            "id": packet["id"],
                            "error": {
                                "code": -32601,
                                "message": "Interactive tools are disabled",
                            },
                        }
                    )
                elif (fut := self.pending.get(packet["id"])) and not fut.done():
                    if "error" in packet:
                        fut.set_exception(CodexError(packet["error"]["message"]))
                    else:
                        fut.set_result(packet.get("result"))
        finally:
            for fut in self.pending.values():
                if not fut.done():
                    fut.set_exception(CodexError("Codex 连接中断"))
            self.events.put_nowait(("disconnected", {}))

    async def _tool(self, packet, handler):
        try:
            result = await handler(packet["params"])
        except Exception:
            result = {"success": False, "errorMessage": "工具执行失败"}
        with contextlib.suppress(OSError, RuntimeError):
            await self._write({"id": packet["id"], "result": result})

    async def start(self, *, role="", native=False, model=None, tools=None):
        opts = {
            "cwd": self.work.name,
            "approvalPolicy": "never",
            "sandbox": "read-only",
            "ephemeral": True,
            "serviceTier": "default",
        }
        if model:
            opts["model"] = model
        if not native:
            opts["environments"] = []
            opts["isolatedDynamicTools"] = True
            opts["dynamicTools"] = []
            opts["baseInstructions"] = "你是群聊成员，只用文字回答，不使用工具，不冒充其他人。"
            opts["developerInstructions"] = role or "请使用用户的语言回答。"
        if role:
            opts["developerInstructions"] = role
        if native:
            config = (await self.rpc("config/read", {"includeLayers": False}))["config"]
            opts["config"] = {
                "mcp_servers": {
                    name: {"enabled": False} for name in (config.get("mcp_servers") or {})
                }
            }
            if self.bridge_url:
                opts["config"]["mcp_servers"]["swarm"] = {
                    "url": self.bridge_url,
                    "enabled": True,
                    "required": True,
                    "tool_timeout_sec": (
                        MAVEN_CALL_SECONDS + 5 if "swarm_maven" in self.bridge_writes else 220
                    ),
                }
                # Only the temporary GPTBot server. Its handler rechecks each
                # child's identity and live room grant before touching the project.
                if self.bridge_writes:
                    opts["config"]["mcp_servers"]["swarm"]["tools"] = {
                        name: {"approval_mode": "approve"} for name in self.bridge_writes
                    }
        if tools is None:
            tools = self.tools
        if tools:
            opts["dynamicTools"] = tools
            if not native:
                opts["baseInstructions"] = (
                    "你是群聊成员，只能使用当前会话明确提供的工具。不要冒充其他人。"
                )
        result = await self.rpc("thread/start", opts)
        if result["modelProvider"] != "openai":
            raise CodexError("预期使用 OpenAI 会员登录")
        return result

    async def turn(self, thread_id, prompt, effort=None, *, output_schema=None):
        params = {"threadId": thread_id, "input": [{"type": "text", "text": prompt}]}
        if effort:
            params["effort"] = effort
        if output_schema is not None:
            params["outputSchema"] = output_schema
        return (await self.rpc("turn/start", params))["turn"]["id"]

    async def stop(self, thread_id, turn_id):
        await self.rpc("turn/interrupt", {"threadId": thread_id, "turnId": turn_id}, timeout=5)
