"""Bundled service entry point. The native parent reads one readiness line on stdout."""

import os
import sys
from pathlib import Path


def serve():
    import asyncio
    import json
    import socket

    import uvicorn

    from swarm.api import app, store

    parent = os.getppid()

    async def main():
        if os.environ.pop("GPTBOT_WINDOW_CHANNEL", "") == "1":
            from swarm import screen, screen_pipe

            store.screen = screen.Hub(store, await screen_pipe.Host.inherited())
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
            config = uvicorn.Config(
                app,
                host="127.0.0.1",
                port=port,
                access_log=False,
                log_level="warning",
                loop="asyncio",
                http="h11",
                ws="websockets-sansio",
                lifespan="on",
                timeout_graceful_shutdown=6,
            )
            server = uvicorn.Server(config)
            task = asyncio.create_task(server.serve(sockets=[sock]))
            while not server.started and not task.done():  # noqa: ASYNC110 - uvicorn exposes a flag
                await asyncio.sleep(0.03)
            if not server.started:
                await task
                raise RuntimeError("启动失败，请检查数据目录是否由其他实例使用")
            print(
                json.dumps(
                    {"port": port, "setup": str(store.setup_path), "data": str(store.private)}
                ),
                flush=True,
            )
            while not task.done():
                if parent != os.getppid():
                    server.should_exit = True
                    break
                await asyncio.sleep(0.5)
            try:
                await task
            finally:
                if store.screen:
                    store.screen.revoke()
                    await store.screen.host.close()

    asyncio.run(main())


if __name__ == "__main__":
    # -I -S ignores user packages, startup files and Python environment variables.
    root = Path(__file__).resolve().parent
    runtime = root / "runtime"
    if Path(sys.prefix).resolve() != runtime:
        raise RuntimeError("未加载应用内置解释器")
    # macOS may give the interpreter and the script different aliases for the same directory.
    library_paths = [Path(p).resolve() for p in sys.path]
    sys.path[:] = [
        str(root),
        *(str(p) for p in library_paths if p.is_relative_to(runtime)),
        str(
            runtime
            / "lib"
            / f"python{sys.version_info.major}.{sys.version_info.minor}"
            / "site-packages"
        ),
    ]
    os.environ["SWARM_BUNDLED"] = "1"
    import multiprocessing

    multiprocessing.freeze_support()
    if "--extract-pdf" in sys.argv:
        from swarm.pdf_worker import main

        main()
    else:
        os.umask(0o077)
        data = Path(
            os.environ.get("SWARM_DATA_DIR")
            or Path.home() / "Library" / "Application Support" / "CodexSwarm"
        ).resolve()
        data.mkdir(parents=True, mode=0o700, exist_ok=True)
        os.environ["SWARM_DATA_DIR"] = str(data)
        os.environ["SWARM_CLEAN_INSTALL"] = "1"
        os.chdir(data)
        try:
            serve()
        except KeyboardInterrupt:
            pass
