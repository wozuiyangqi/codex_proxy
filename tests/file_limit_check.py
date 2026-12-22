"""Measure the configured limit using only generated test data."""

import hashlib
import os
import resource
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

from swarm import patches, workspace
from swarm import text_windows as w


def digest(path):
    with path.open("rb") as src:
        return hashlib.file_digest(src, "sha256").hexdigest()


def verify():
    with tempfile.TemporaryDirectory(prefix="gptbot-file-limit-") as tmp:
        root = Path(tmp).resolve()
        vault = root / "private"
        vault.mkdir()
        folder = root / "project"
        folder.mkdir()
        project = workspace.identify(str(folder))
        target = folder / "config.txt"
        original = hashlib.sha256()
        modified = hashlib.sha256()
        block = (b"A" * 62 + b"\r\n") * 16384
        line = 193 * 16384 + 1
        marker = b"status=0"
        with target.open("wb") as out:
            for index in range(256):
                data = marker + block[len(marker) :] if index == 193 else block
                out.write(data)
                original.update(data)
                modified.update(data.replace(marker, b"status=1"))
        assert target.stat().st_size == w.MAX_BYTES == 256 * 2**20
        start = time.monotonic()
        hits = w.search(project, target.name, "status=")
        assert str(line) in hits.text
        read = w.read(project, target.name, start_line=line, end_line=line)
        assert len(read.text) < 100 and "status=0" in read.text
        t1 = time.monotonic()
        key = "a" * 32
        change = patches.plan(
            project,
            target.name,
            [{"line": line, "old_text": "status=0", "new_text": "status=1"}],
            read.version,
            read.spans,
        )
        write_log = []
        raw = os.pwrite

        def record(handle, data, offset):
            sent = raw(handle, data, offset)
            write_log.append((offset, sent))
            return sent

        with patch.object(os, "pwrite", record):
            patches.backup(vault, key, change)
            receipt = patches.publish(vault, key, change, change["version"])
        t2 = time.monotonic()
        if receipt["cloned"]:
            assert write_log == [(193 * 2**20 + 7, 1)], write_log[:5]
        assert digest(target) == modified.hexdigest()
        assert digest(vault / "backups" / "workspace" / key) == original.hexdigest()
        t3 = time.monotonic()
        patches.publish(vault, key, change, receipt["version"], undo=True)
        t4 = time.monotonic()
        assert digest(target) == original.hexdigest()
        assert list(folder.iterdir()) == [target]
        print(
            "file bytes",
            target.stat().st_size,
            "replacement at line",
            line,
            "char count to agent",
            len(hits.text) + len(read.text),
        )
        print(
            "clone",
            receipt["cloned"],
            "bytes via pwrite",
            sum(n for _, n in write_log),
            "time (s) search/read, edit, undo",
            *[round(n, 3) for n in (t1 - start, t2 - t1, t4 - t3)],
        )
        if sys.platform == "darwin":
            print(
                "peak process memory MiB",
                round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 2**20, 1),
            )
        print(
            "PASS original, modified and restored checksums match independently generated expectations"
        )


if __name__ == "__main__":
    verify()
