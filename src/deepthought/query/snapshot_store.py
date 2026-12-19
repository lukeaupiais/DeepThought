"""What a server learned about a complete snapshot, kept on disk between
processes.

The planner reads the same snapshot facts on every plan over a snapshot
(each node's links, a reader's callers traced to where its input comes in,
every flow of the system), and keeps them in memory while the process
lives (``blast_radius.snapshot_cached``, ``blast_radius._snapshot_reads``,
the planner's reader traces). A new process read them all again: on a
large code base the first plan change paid a minute for facts the last
process already had.

Each memory registers what it holds for one snapshot (``register``); the
store writes it to a file named by the database, the snapshot and its
complete marker (node and content hash), so a snapshot written again, or
another database, never reads another's file. ``warm`` loads the file
before a plan reads the snapshot, and ``save_soon`` writes it again once
the memories grew, in the background. The file is only ever a copy of
what the snapshot answers: deleting it costs time, never an answer.

``DEEPTHOUGHT_SNAPSHOT_STORE`` names the folder (default
``~/.cache/deepthought/snapshots``); ``off`` keeps nothing on disk.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import pickle
import time
import weakref
from pathlib import Path

log = logging.getLogger(__name__)

# {name: (export, restore)}: ``export(service, repo, snapshot, marker)``
# gives what a memory holds for the snapshot (picklable, a copy safe to
# write while the memory grows); ``restore(service, repo, snapshot,
# marker, held)`` puts it back.
_MEMORIES = {}

# Snapshot files kept in the folder, newest first; older ones are deleted.
KEPT_FILES = 4
# The shortest time between two writes of one snapshot's file.
SAVE_EVERY = 20.0

_MARKER = (
    "MATCH (s:AnalysisSnapshot {repo_url: $repo_url, snapshot_id: $snapshot_id, "
    "status: 'complete'}) RETURN elementId(s) AS id, s.content_hash AS hash"
)
_DATABASE = "CALL db.info() YIELD id RETURN id"

# {service: {(repo, snapshot): state}}: the snapshots a server warmed.
_WARMED = weakref.WeakKeyDictionary()


def register(name, export, restore):
    """Keep the memory ``name`` with each snapshot's file."""
    _MEMORIES[name] = (export, restore)


def folder():
    """The store's folder, or None when nothing is kept on disk."""
    named = os.environ.get("DEEPTHOUGHT_SNAPSHOT_STORE", "")
    if named.lower() in ("off", "0", "false", "no"):
        return None
    if named:
        return Path(named)
    return Path.home() / ".cache" / "deepthought" / "snapshots"


async def _identity(service, repo_url, snapshot_id):
    """``(file name, marker)`` of a complete snapshot, or None."""
    async with service.driver.session(
        database=service.database, default_access_mode="READ"
    ) as session:
        marker = await (
            await session.run(_MARKER, repo_url=repo_url, snapshot_id=snapshot_id)
        ).data()
        if len(marker) != 1:
            return None
        database = await (await session.run(_DATABASE)).data()
    marker = (marker[0]["id"], marker[0]["hash"])
    name = hashlib.sha256(
        repr(
            (database[0]["id"] if database else None, repo_url, snapshot_id, marker)
        ).encode()
    ).hexdigest()[:32]
    return name + ".pickle", marker


async def warm(service, repo_url, snapshot_id):
    """Load the snapshot's file into the registered memories, once per
    server and snapshot. Never fails: without a file the memories fill as
    the snapshot is read."""
    where = folder()
    try:
        warmed = _WARMED.setdefault(service, {})
    except TypeError:  # nothing to keep memories for
        return
    if where is None or (repo_url, snapshot_id) in warmed:
        return
    state = warmed[(repo_url, snapshot_id)] = {"file": None, "saved": None}
    try:
        found = await _identity(service, repo_url, snapshot_id)
        if found is None:
            return
        name, marker = found
        state.update(file=where / name, marker=marker, at=0.0)
        if not state["file"].exists():
            return
        held = await asyncio.to_thread(_read, state["file"])
        for memory, (_, restore) in _MEMORIES.items():
            if memory in held:
                restore(service, repo_url, snapshot_id, marker, held[memory])
        state["saved"] = _sizes(held)
        os.utime(state["file"])
    except Exception:  # noqa: BLE001 - a copy, never needed for an answer
        log.warning("snapshot store: could not load %s", state["file"], exc_info=True)


def _read(path):
    with open(path, "rb") as f:
        return pickle.load(f)


def _sizes(held):
    return {k: len(v) if hasattr(v, "__len__") else 1 for k, v in held.items()}


def save_soon(service):
    """Write each warmed snapshot's file again, in the background, when its
    memories grew since the last write and none was written in the last
    ``SAVE_EVERY`` seconds."""
    for (repo_url, snapshot_id), state in list(_WARMED.get(service, {}).items()):
        if state.get("file") is None or state.get("writing"):
            continue
        wait = SAVE_EVERY - (time.monotonic() - state["at"])
        if wait > 0:
            # Written once the wait is over, though no change comes then.
            if not state.get("later"):
                state["later"] = True
                asyncio.get_running_loop().call_later(
                    wait, _later, weakref.ref(service), state
                )
            continue
        held = {
            memory: export(service, repo_url, snapshot_id, state["marker"])
            for memory, (export, _) in _MEMORIES.items()
        }
        held = {k: v for k, v in held.items() if v}
        if not held or _sizes(held) == state["saved"]:
            continue
        state["writing"] = True
        state["at"] = time.monotonic()
        task = asyncio.get_running_loop().create_task(
            asyncio.to_thread(_write, state["file"], held)
        )
        task.add_done_callback(lambda t, s=state, h=_sizes(held): _written(t, s, h))


def _later(service, state):
    state["later"] = False
    service = service()
    if service is not None:
        save_soon(service)


def _written(task, state, sizes):
    state["writing"] = False
    if task.cancelled() or task.exception() is not None:
        log.warning(
            "snapshot store: could not write %s",
            state["file"],
            exc_info=task.exception(),
        )
        return
    state["saved"] = sizes


def _write(path, held):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(f".{os.getpid()}.part")
    with open(temporary, "wb") as f:
        pickle.dump(held, f, protocol=pickle.HIGHEST_PROTOCOL)
    os.replace(temporary, path)
    files = sorted(
        path.parent.glob("*.pickle"), key=lambda p: p.stat().st_mtime, reverse=True
    )
    for old in files[KEPT_FILES:]:
        old.unlink(missing_ok=True)


async def flush(service):
    """Write every warmed snapshot's file now if its memories grew, and wait
    for the writes (a server shutting down, a test)."""
    for state in _WARMED.get(service, {}).values():
        if state.get("file") is not None:
            state["at"] = float("-inf")
    save_soon(service)
    while any(s.get("writing") for s in _WARMED.get(service, {}).values()):
        await asyncio.sleep(0.05)
