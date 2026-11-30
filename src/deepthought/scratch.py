"""Scratch directories the engine makes in the system's temporary directory.

An index run downloads modules and packages into scratch directories, which
can take gigabytes on a large monorepo. A run that is killed never removes
them, and the next run on the same machine then has that much less disk:
on a full disk the go command cannot unpack the modules scip-go loads, and
calls into them bind nowhere. Each directory made here is marked with the
process that owns it, and ``remove_abandoned`` (run when an index run
starts) removes the directories whose owner is no longer running.
"""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import tempfile
import time

PREFIX = "deepthought-"
OWNER = ".deepthought-owner.json"
# A directory of an earlier engine version carries no owner mark: it is
# removed once it has not changed for this long, longer than any run.
UNMARKED_AGE_SECONDS = 24 * 3600


def _started(pid):
    """When process ``pid`` started (clock ticks since boot, from
    /proc/<pid>/stat), or None where /proc does not say."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return None
    # The command name is in parentheses and may hold spaces.
    fields = stat[stat.rfind(")") + 2 :].split()
    return fields[19] if len(fields) > 19 else None


def _alive(pid, started):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    # A pid reused by another process has another start time.
    return started is None or _started(pid) in (None, started)


def make_directory(prefix):
    """A new directory under the temporary directory, marked as this
    process's (``tempfile.mkdtemp``); the caller removes it."""
    directory = tempfile.mkdtemp(prefix=prefix)
    pid = os.getpid()
    Path(directory, OWNER).write_text(
        json.dumps({"pid": pid, "started": _started(pid)})
    )
    return directory


@contextmanager
def temporary_directory(prefix):
    """``tempfile.TemporaryDirectory`` with the owner mark."""
    directory = make_directory(prefix)
    try:
        yield directory
    finally:
        shutil.rmtree(directory, ignore_errors=True)


def remove_abandoned(base=None, now=None):
    """Remove the engine's scratch directories under ``base`` (the
    temporary directory) whose owning process has ended, and unmarked ones
    unchanged for a day. Returns the removed paths."""
    base = Path(base or tempfile.gettempdir())
    now = time.time() if now is None else now
    removed = []
    try:
        candidates = [p for p in base.iterdir() if p.name.startswith(PREFIX)]
    except OSError:
        return removed
    for path in sorted(candidates):
        if path.is_symlink() or not path.is_dir():
            continue
        try:
            owner = json.loads((path / OWNER).read_text())
        except (OSError, ValueError):
            owner = None
        if isinstance(owner, dict) and isinstance(owner.get("pid"), int):
            if _alive(owner["pid"], owner.get("started")):
                continue
        else:
            try:
                if now - path.stat().st_mtime < UNMARKED_AGE_SECONDS:
                    continue
            except OSError:
                continue
        shutil.rmtree(path, ignore_errors=True)
        removed.append(str(path))
    return removed
