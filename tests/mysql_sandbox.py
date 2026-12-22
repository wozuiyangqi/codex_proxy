"""An explicit local-only disposable target, independent of every application database."""

from contextlib import contextmanager
from uuid import uuid4

import pymysql

from swarm.db import settings


@contextmanager
def temporary_schema():
    _, options = settings()
    name = "gptbot_check_" + uuid4().hex
    cfg = dict(name=name, user=options["user"], port=options["port"], password=options["password"])
    with pymysql.connect(**options) as conn, conn.cursor() as cur:
        cur.execute(f"CREATE DATABASE `{name}` CHARACTER SET utf8mb4")
        try:
            cur.execute(f"USE `{name}`")
            yield cfg, cur
        finally:
            assert name.startswith("gptbot_check_") and len(name) == 45
            cur.execute(f"DROP DATABASE `{name}`")
