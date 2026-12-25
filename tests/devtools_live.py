"""macOS smoke test of the installed Conda CLI in a temporary project, without package changes."""

import asyncio
import os
import tempfile
from pathlib import Path

from swarm import devtools, workspace


async def smoke():
    async def check():
        return None

    with tempfile.TemporaryDirectory(prefix="gptbot-conda-test-") as tmp:
        root = await asyncio.to_thread(Path(tmp).resolve)
        (root / "test_example.py").write_text("def test_add():\n    assert 1 + 1 == 2\n")
        grant = devtools.CondaGrant(
            mode="run", environment=os.environ.get("CONDA_DEFAULT_ENV", "base")
        )
        for action in ("version", "list", "pytest"):
            code, result = await devtools.conda(workspace.identify(str(root)), grant, action, check)
            print(action, code, result[-500:] if code else "ok", flush=True)
            assert not code
            if action == "pytest":
                assert "1 passed" in result
        assert not (root / ".pytest_cache").exists()


if __name__ == "__main__":
    asyncio.run(smoke())
