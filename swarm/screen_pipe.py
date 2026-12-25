"""Private stream to the Cocoa parent. No listener, CLI command or window id."""

import asyncio
import json
import os
import socket
from contextlib import suppress

from .screen import UNAVAILABLE


class Host:
    def __init__(self, reader, writer):
        self.reader = reader
        self.writer = writer
        self.on_stop = lambda key: None
        self.pending = {}
        self.serial = 0
        self.available = True
        self.task = asyncio.create_task(self.receive())

    @classmethod
    async def connect(cls, sock):
        reader, writer = await asyncio.open_connection(sock=sock, limit=6 * 1024 * 1024)
        return cls(reader, writer)

    @classmethod
    async def inherited(cls):
        return await cls.connect(cls.detach_stdin())

    @staticmethod
    def detach_stdin():
        # Replace fd 0 before the server or any of its subprocesses can start.
        channel = socket.socket(fileno=os.dup(0))
        with open(os.devnull, "rb") as null:
            os.dup2(null.fileno(), 0)
        if channel.family != socket.AF_UNIX or channel.type != socket.SOCK_STREAM:
            channel.close()
            raise RuntimeError("窗口连接类型不正确")
        return channel

    def stop(self, key):
        if self.available:
            self.send(0, "stop", {"lease": key})

    def send(self, seq, op, params):
        self.writer.write(
            (json.dumps(dict(seq=seq, op=op, **params), ensure_ascii=False) + "\n").encode()
        )

    async def call(self, op, **params):
        if not self.available or len(self.pending) >= 8:
            raise ValueError(UNAVAILABLE)
        self.serial += 1
        seq = self.serial
        future = self.pending[seq] = asyncio.get_running_loop().create_future()
        try:
            # The first on-device Vision language model load can exceed 20s.
            async with asyncio.timeout({"pick": 145, "view": 55}.get(op, 16)):
                self.send(seq, op, params)
                await self.writer.drain()
                return await future
        finally:
            self.pending.pop(seq, None)

    async def receive(self):
        try:
            while packet := await self.reader.readline():
                message = json.loads(packet)
                if message.get("event") == "stop" and isinstance(message.get("lease"), str):
                    self.on_stop(message["lease"])
                    continue
                future = self.pending.get(message.get("seq"))
                if not future or future.done():
                    continue
                if message.get("error"):
                    future.set_exception(ValueError(str(message["error"])[:230]))
                elif isinstance(message.get("result"), dict):
                    future.set_result(message["result"])
                else:
                    future.set_exception(ValueError("无效的原生回执"))
        except OSError, ValueError, TypeError, AttributeError:
            pass
        finally:
            self.available = False
            self.on_stop(None)
            for future in self.pending.values():
                if not future.done():
                    future.set_exception(ConnectionError("窗口通道已关闭"))
            self.writer.close()

    async def close(self):
        self.writer.close()
        self.task.cancel()
        with suppress(asyncio.CancelledError, OSError):
            await self.task
