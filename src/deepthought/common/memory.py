"""How much memory this process and the programs it starts may still use,
read from the kernel (``/proc``) and the cgroup v1 or v2 memory limit of
the container it runs in."""

import atexit
from contextlib import contextmanager
import itertools
import os
from pathlib import Path
import shutil
import tempfile
import threading


def available_memory(meminfo="/proc/meminfo", swap=True):
    """Bytes this process may still use: the smaller of the kernel's
    MemAvailable and the room left under a cgroup v2 or v1 memory limit
    (page cache counted as free, as MemAvailable counts it); None when none
    can be read. Memory swapped out is not free: what processes hold in swap
    they take back as they run, so MemAvailable is less the swap in use (a
    box with swap otherwise seems to have room while it pages programs and
    the analysis out). With ``swap`` false the swap in use is left to the
    caller, which counts it only for the processes that will run (a process
    waiting on others, as the analysis waits on its call graph programs,
    takes nothing back while it waits)."""
    limits = []
    try:
        with open(meminfo) as lines:
            found = {
                fields[0].rstrip(":"): int(fields[1]) * 1024
                for fields in (line.split() for line in lines)
                if len(fields) >= 2 and fields[1].isdigit()
            }
        swapped = found.get("SwapTotal", 0) - found.get("SwapFree", 0)
        if not swap:
            swapped = 0
        limits.append(max(0, found["MemAvailable"] - max(0, swapped)))
    except (OSError, ValueError, KeyError):
        pass
    for room in (_cgroup_v2_room(), _cgroup_v1_room()):
        if room is not None:
            limits.append(room)
    return min(limits) if limits else None


def _cgroup_v2_room(cgroups="/proc/self/cgroup", base="/sys/fs/cgroup"):
    """The least room left under the cgroup v2 memory limits this process is
    in: its own group's (a service or a session given a limit) and those of
    the groups above it, up to the container's. None without one."""
    base = Path(base)
    try:
        own = next(
            line.split(":", 2)[2].strip()
            for line in Path(cgroups).read_text().splitlines()
            if line.startswith("0::")
        )
    except (OSError, StopIteration):
        own = "/"
    group = base / own.lstrip("/")
    if ".." in group.parts:
        group = base  # outside what this container sees
    rooms = []
    for directory in (group, *group.parents):
        try:
            maximum = (directory / "memory.max").read_text().strip()
            if maximum != "max":
                stat = _memory_stat(directory / "memory.stat")
                used = stat["anon"] + stat.get("shmem", 0) + stat.get("file_mapped", 0)
                rooms.append(max(0, int(maximum) - used))
        except (OSError, ValueError, KeyError):
            pass
        if directory == base:
            break
    return min(rooms) if rooms else None


def _cgroup_v1_room(cgroups="/proc/self/cgroup", base="/sys/fs/cgroup/memory"):
    """The room left under this process's cgroup v1 memory limit (a
    container's, below the machine's memory): the limit less the memory its
    processes hold (anonymous, shared and mapped pages); the page cache the
    kernel reclaims under the limit is free, as MemAvailable counts it.
    None without one."""
    try:
        path = next(
            line.split(":", 2)[2].strip()
            for line in Path(cgroups).read_text().splitlines()
            if line.split(":", 2)[1:2] == ["memory"]
        )
        directory = Path(base) / path.lstrip("/")
        if not directory.is_dir():
            directory = Path(base)  # the cgroup is mounted as the root
        limit = int((directory / "memory.limit_in_bytes").read_text())
        stat = _memory_stat(directory / "memory.stat")
        used = sum(
            stat.get(f"total_{name}", stat.get(name, 0))
            for name in ("rss", "shmem", "mapped_file")
        )
    except (OSError, ValueError, StopIteration):
        return None
    if limit >= 1 << 60:  # unlimited
        return None
    return max(0, limit - used)


def _memory_stat(path):
    return {
        fields[0]: int(fields[1])
        for fields in (line.split() for line in path.read_text().splitlines())
        if len(fields) == 2
    }


def swapped_bytes(pid):
    """The memory process ``pid`` holds swapped out, or 0 when it cannot be
    read."""
    try:
        for line in Path(f"/proc/{pid}/status").read_text().splitlines():
            if line.startswith("VmSwap:"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return 0


def swap_free(meminfo="/proc/meminfo"):
    """Swap the kernel may still page processes out to, in bytes (0 when
    there is none or it cannot be read)."""
    try:
        with open(meminfo) as lines:
            for line in lines:
                if line.startswith("SwapFree:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return 0


def resident_bytes(pid):
    """The memory process ``pid`` holds, resident or swapped out (it takes
    the swapped pages back as it runs), or None when it cannot be read."""
    try:
        pages = int(Path(f"/proc/{pid}/statm").read_text().split()[1])
    except (OSError, ValueError, IndexError):
        return None
    return pages * os.sysconf("SC_PAGE_SIZE") + swapped_bytes(pid)


# Programs that each hold gigabytes while they run (the SCIP indexers,
# beside which the Go call graph's programs run in a process of their own):
# each running one keeps a file in a directory the analysis process and the
# processes it starts share through the environment. The call graph's
# memory gate makes room for them.
# What such a program is taken to need when nothing says how much it will.
HEAVY_NEED = 3 << 30
HEAVY_PROGRAMS_VARIABLE = "DEEPTHOUGHT_HEAVY_PROGRAMS"
_HEAVY_COUNT = itertools.count()


def heavy_programs_directory():
    """The directory of running heavy programs: ``$DEEPTHOUGHT_HEAVY_
    PROGRAMS``, else a new one it then names for this process and those it
    starts (removed when this process ends)."""
    directory = os.environ.get(HEAVY_PROGRAMS_VARIABLE)
    if directory and Path(directory).is_dir():
        return Path(directory)
    directory = tempfile.mkdtemp(prefix="deepthought-heavy-")
    os.environ[HEAVY_PROGRAMS_VARIABLE] = directory
    atexit.register(_remove_heavy_directory, directory, os.getpid())
    return Path(directory)


def _remove_heavy_directory(directory, creator):
    # Not from a forked process ending: the directory outlives it.
    if os.getpid() == creator:
        shutil.rmtree(directory, ignore_errors=True)


@contextmanager
def heavy_program(need=None, *, alone=False):
    """Count a memory-heavy program as running for the ``with`` block.

    With ``need``, the bytes the program may grow to (a Node program's heap
    limit), the block first waits until the program fits beside the heavy
    programs running: none runs, or the memory available holds ``need``
    besides the needs they declared (what they hold already is counted
    twice, so programs that might not fit together run one after another).
    ``alone`` waits until no other heavy program runs: for a program sized
    to the memory free when it starts (Node's heap from the free memory),
    which would otherwise count on the same free memory as the others; no
    other heavy program starts beside it. The block gets ``declare(need)``
    to state such a program's need once it is sized."""
    directory = heavy_programs_directory()
    marker = directory / f"{os.getpid()}-{next(_HEAVY_COUNT)}"
    with _ADMITTING:
        while not _room_for(directory, 0 if alone else need, alone):
            _ADMITTING.wait(timeout=HEAVY_WAIT_SECONDS)
        _mark(marker, need, alone)

    def declare(bytes_):
        _mark(marker, bytes_, alone)

    try:
        yield declare
    finally:
        marker.unlink(missing_ok=True)
        with _ADMITTING:
            _ADMITTING.notify_all()


# How often a heavy program waiting for room looks again (programs of other
# processes end without telling this one).
HEAVY_WAIT_SECONDS = 2
_ADMITTING = threading.Condition()


def _mark(marker, need, alone):
    # A program running alone is marked so: none starts beside it.
    marker.write_text(str(int(need or 0)) + (_ALONE if alone else ""))


_ALONE = " alone"


def _room_for(directory, need, alone=False):
    """Whether a heavy program needing ``need`` bytes (None: not known) fits
    beside those running now; ``alone``: whether none runs. None fits
    beside a program running alone."""
    needs = _running_needs(directory)
    if needs is None:
        return True
    if alone or any(running_alone for _, running_alone in needs):
        return False
    if need is None:
        return True
    available = available_memory()
    return available is None or available >= need + sum(n for n, _ in needs)


def _running_needs(directory):
    """(need in bytes, 0 when not declared; whether it runs alone) of each
    heavy program running now, None when none runs."""
    try:
        names = os.listdir(directory)
    except OSError:
        return None
    needs = []
    for name in names:
        pid = name.partition("-")[0]
        if not (pid.isdigit() and Path(f"/proc/{pid}").exists()):
            continue
        try:
            text = (directory / name).read_text().strip()
        except OSError:
            continue
        alone = text.endswith(_ALONE)
        text = text.removesuffix(_ALONE)
        needs.append((int(text) if text.isdigit() else 0, alone))
    return needs or None


def heavy_programs_running():
    """How many programs ``heavy_program`` counts run now, in this process
    or another sharing its directory; those of a process that ended (killed
    inside the block) are left out."""
    directory = os.environ.get(HEAVY_PROGRAMS_VARIABLE)
    if not directory:
        return 0
    try:
        names = os.listdir(directory)
    except OSError:
        return 0
    running = 0
    for name in names:
        pid = name.partition("-")[0]
        if pid.isdigit() and Path(f"/proc/{pid}").exists():
            running += 1
    return running
