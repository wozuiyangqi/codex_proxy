"""Permission-checked file changes with write-ahead backups and guarded undo."""

import asyncio
import errno
import json
import logging
import unicodedata
from uuid import uuid7

from . import patches, workspace
from .db import OWNER, encode, now

logger = logging.getLogger(__name__)
PAGE_SIZE = 40
ACTION_LABELS = {
    "pending": "待审批，未写入",
    "expired": "已过期，未写入",
    "rejected": "已拒绝，未写入",
    "failed": "执行失败，请核对当前文件",
    "interrupted": "执行中断，请核对当前文件",
    "running": "正在执行，尚无写入回执",
    "approved": "曾批准执行，仍需确认当前文件",
}


async def recent_actions(store, room, project):
    """Return just paths and states, never draft bodies, local roots or test output."""
    if not project or await store.workspace(room) != project:
        return {}
    paths = "JSON_EXTRACT(a.data,'$.path')"
    if not store.file:
        paths = f"JSON_UNQUOTE({paths})"
    rows = await store.all(
        f"SELECT a.status, {paths} AS filename, JSON_EXTRACT(a.data,'$.project') AS binding "
        "FROM swarm_actions a JOIN rooms r ON r.id=a.room "
        "WHERE a.room=%s AND r.owner_id=%s ORDER BY a.msg DESC LIMIT 64",
        (room, OWNER),
    )
    notes = {}
    for row in rows:
        path = row["filename"]
        if not path or not row["binding"] or row["status"] not in ACTION_LABELS:
            continue
        if json.loads(row["binding"]) != project:
            continue
        try:
            workspace.writable(path)
        except ValueError:
            continue
        notes.setdefault(path, ACTION_LABELS[row["status"]])
    return notes


def target_key(project, path):
    # APFS can treat canonically equivalent names and case variants as aliases.
    name = unicodedata.normalize("NFC", path).casefold()
    return workspace.digest(f"{project['dev']}:{project['ino']}:{name}")


def reason(error):
    if isinstance(error, UnicodeError):
        return "仅支持 UTF-8 文本文件"
    if isinstance(error, ValueError):
        return str(error)[:240]
    if isinstance(error, FileNotFoundError):
        return "文件或目录不存在，请核对项目相对路径"
    if isinstance(error, FileExistsError):
        return "目标路径已存在"
    if isinstance(error, PermissionError):
        return "系统拒绝访问，请检查项目的读写权限"
    if isinstance(error, (NotADirectoryError, IsADirectoryError)) or error.errno == errno.ELOOP:
        return "路径类型不符，不能经过符号链接或将文件作为目录"
    if error.errno == errno.ENOSPC:
        return "磁盘空间不足"
    return "无法访问项目文件，请检查目录和文件状态"


async def finish(operation):
    """Cancellation may stop a chat, but never split a disk write from its receipt."""
    task = asyncio.create_task(operation)
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await task
        raise


async def authorize(store, room, member, project, access):
    rows = await store.all(
        "SELECT m.name,b.config FROM members m JOIN rooms r ON r.id=m.room "
        "JOIN swarm_bindings b ON b.member_id=m.id "
        "WHERE m.room=%s AND m.id=%s AND r.owner_id=%s",
        (room, member, OWNER),
    )
    if not rows or json.loads(rows[0]["config"]).get("access") not in access:
        raise ValueError("成员项目权限已撤销或变更")
    if not project or await store.workspace(room) != project:
        raise ValueError("项目授权已变更")
    return rows[0]["name"]


def reviewed_plan(draft):
    # Old pending approvals stored the content hash but no inode or backup.
    if "version" in draft:
        return draft
    plan = workspace.proposal(draft["project"], draft["path"], draft["content"])
    if plan["base"] != draft["base"]:
        raise workspace.Conflict("写入冲突，原文件已发生变化，请重新申请")
    return plan


async def write(
    store,
    room,
    member,
    msg,
    project,
    path,
    *,
    content=None,
    edits=None,
    spans=(),
    expected=None,
    owners=None,
    reviewed=None,
    active=None,
):
    """Caller holds store.change_lock until both the change and its receipt are durable."""
    workspace.writable(path)
    source = "review" if reviewed is not None else "auto"
    actor = await authorize(
        store, room, member, project, {"propose"} if reviewed else {"auto", "develop"}
    )
    key = target_key(project, path)
    change = uuid7()
    kind = "mkdir" if content is None and reviewed is None else "write"
    if edits is not None or (reviewed and reviewed["kind"] == "patch"):
        kind = "patch"
    info = dict(
        actor=actor,
        path=path,
        root=project["path"],
        source=source,
        created=change.time,
        kind=kind,
        has_backup=False,
    )
    data = {"project": project}
    status = "writing"
    try:
        if owners is not None and key in owners and owners[key] != member:
            raise workspace.Conflict("写入冲突，本轮已有其他成员修改该路径，请在下一轮重新读取")
        if reviewed is not None:
            data = await asyncio.to_thread(reviewed_plan, reviewed)
        elif edits is not None:
            data = await asyncio.to_thread(patches.plan, project, path, edits, expected, spans)
        elif content is None:
            data = await asyncio.to_thread(workspace.new_directory, project, path)
        else:
            data = await asyncio.to_thread(workspace.proposal, project, path, content, expected)
        if data["kind"] == "write":
            info["has_backup"] = data["before"] is not None
            info["kind"] = "modify" if info["has_backup"] else "create"
        elif data["kind"] == "patch":
            info.update(
                edit_count=len(data["edits"]),
                size_before=data["size_before"],
                size_after=data["size_after"],
            )
        if info["has_backup"] or data["kind"] == "patch":
            # Undoing a later edit atomically restores a new inode. Link to the exact
            # previous receipt so earlier edits remain reversible, in reverse order.
            previous = await store.all(
                "SELECT change_id,info FROM swarm_changes WHERE target=%s AND status='applied' "
                "ORDER BY change_id DESC LIMIT 1",
                (key,),
            )
            if previous and json.loads(previous[0]["info"]).get("version") == data["version"]:
                info["previous"] = previous[0]["change_id"]
    except (ValueError, OSError) as error:
        status = "conflict" if isinstance(error, workspace.Conflict) else "failed"
        info["result"] = reason(error)

    # Allocate the journal entry before creating even a private snapshot. Large
    # snapshots are keyed by this ID and are marked ready before publication.
    try:
        await store.execute(
            "INSERT INTO swarm_changes(change_id,room,msg,member_id,target,status,info,data) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
            (change.hex, room, msg, member, key, status, encode(info), encode(data)),
        )
    except Exception as exc:
        logger.error("Could not persist project backup: %s", type(exc).__name__)
        raise ValueError("无法保存备份和修改记录，未操作项目，请检查本机存储") from exc
    if status == "writing":
        try:
            if active is not None and not active():
                raise ValueError("成员已停止，未写入")
            if data["kind"] == "patch":
                await asyncio.to_thread(patches.backup, store.private, change.hex, data)
                info["has_backup"] = True
                try:
                    await store.execute(
                        "UPDATE swarm_changes SET info=%s WHERE change_id=%s",
                        (encode(info), change.hex),
                    )
                except Exception as exc:
                    raise ValueError("无法登记原文件备份，未操作项目") from exc
                receipt = await asyncio.to_thread(
                    patches.publish, store.private, change.hex, data, data["version"], active=active
                )
                info["cloned"] = receipt["cloned"]
                info["result"] = f"已局部修改 {path}（{info['edit_count']} 处）"
            else:
                receipt = await asyncio.to_thread(workspace.install, data)
                info["result"] = ("已创建目录 " if info["kind"] == "mkdir" else "已写入 ") + path
            info["version"] = receipt["version"]
            data = data | {"made": receipt["made"]}
            status = "applied"
            if owners is not None:
                owners[key] = member
        except (ValueError, OSError) as error:
            status = "conflict" if isinstance(error, workspace.Conflict) else "failed"
            info["result"] = reason(error)
        # Retrying the receipt is idempotent. Never repeat a filesystem operation
        # just because a database connection dropped after publication.
        for attempt in range(2):
            try:
                await store.execute(
                    "UPDATE swarm_changes SET status=%s,info=%s,data=%s WHERE change_id=%s",
                    (status, encode(info), encode(data), change.hex),
                )
                break
            except Exception as exc:
                if attempt:
                    outcome = "项目已修改" if status == "applied" else "项目未写入"
                    raise ValueError(
                        outcome + "，回执保存失败，请核对修改记录，切勿重复操作"
                    ) from exc
    return info | {"id": change.hex, "status": status}


def summary(row):
    info = json.loads(row["info"])
    info.pop("previous", None)
    info.pop("version", None)
    if row["status"] == "interrupted":
        info["result"] = "服务中断，请核对项目实际内容和备份，系统不会自动重复写入"
    return info | dict(
        id=row["change_id"], status=row["status"], msg=row["msg"], member_id=row["member_id"]
    )


async def history(store, room, before):
    sql = "SELECT change_id,msg,member_id,status,info FROM swarm_changes WHERE room=%s"
    args = [room]
    if before:
        sql += " AND change_id<%s"
        args.append(before)
    rows = await store.all(sql + " ORDER BY change_id DESC LIMIT %s", (*args, PAGE_SIZE + 1))
    return dict(items=[summary(row) for row in rows[:PAGE_SIZE]], more=len(rows) > PAGE_SIZE)


async def get(store, room, key):
    rows = await store.all(
        "SELECT * FROM swarm_changes WHERE room=%s AND change_id=%s", (room, key)
    )
    if not rows:
        raise LookupError("找不到修改记录")
    return rows[0], json.loads(rows[0]["data"])


async def rollback(store, room, key):
    row, data = await get(store, room, key)
    if row["status"] != "applied":
        raise ValueError("仅可回滚已生效且尚未回滚的记录")
    if await store.workspace(room) != data["project"]:
        raise ValueError("项目已解绑或更换，请先重新绑定原项目")
    info = json.loads(row["info"])
    await store.execute("UPDATE swarm_changes SET status='rolling_back' WHERE change_id=%s", (key,))
    try:
        if data["kind"] == "patch":
            receipt = await asyncio.to_thread(
                patches.publish, store.private, key, data, info["version"], undo=True
            )
            restored = receipt["version"]
        else:
            restored = await asyncio.to_thread(
                workspace.restore, data, dict(made=data["made"], version=info["version"])
            )
    except (OSError, ValueError) as exc:
        if isinstance(exc, workspace.Conflict):
            message = str(exc)
            if message.startswith("写入冲突"):
                message = "回滚冲突，文件已被修改或替换。请先回滚较新的记录，或下载原文件核对。"
        else:
            message = "回滚冲突，已保留当前内容。" + reason(exc)
        info["rollback_error"] = message
        await store.execute(
            "UPDATE swarm_changes SET status='applied',info=%s WHERE change_id=%s",
            (encode(info), key),
        )
        raise ValueError(info["rollback_error"]) from exc
    info.pop("rollback_error", None)
    info.update(reverted_at=now(), result="已恢复修改前的状态")
    async with store.transaction() as cur:
        if restored and info.get("previous"):
            await cur.execute(
                "SELECT info FROM swarm_changes WHERE change_id=%s AND target=%s "
                "AND status='applied' FOR UPDATE",
                (info["previous"], row["target"]),
            )
            if prior := await cur.fetchone():
                previous = json.loads(prior["info"])
                if previous["version"] == data["version"]:
                    previous["version"] = restored
                    await cur.execute(
                        "UPDATE swarm_changes SET info=%s WHERE change_id=%s",
                        (encode(previous), info["previous"]),
                    )
        await cur.execute(
            "UPDATE swarm_changes SET status='reverted',info=%s WHERE change_id=%s",
            (encode(info), key),
        )
    return summary(row | {"status": "reverted", "info": encode(info)})
