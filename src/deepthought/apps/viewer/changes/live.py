"""Keep one workspace's graph in step with its files (``view --live``).

A person editing code wants the picture to follow each save, and to see it
against what they started from. ``LiveWorkspace`` watches a workspace and:

- **re-indexes on save**: it notes each file's size and modification time
  (the files Git tracks or would add, or every file outside a Git
  checkout), and when they change and stay still for a moment it runs
  ``deepthought-graph index`` on the workspace with the kept tree-sitter
  analysis (``--previous-artifact``), so files that did not change are not
  parsed again. The new snapshot is the **live** one the viewer draws;
- **keeps a base to compare with**: the snapshot of a commit, ``HEAD`` by
  default, or a branch or commit the person picks. A commit already
  indexed is used as it is; otherwise it is indexed from a temporary
  ``git worktree`` of it. A base of ``HEAD`` follows new commits;
- **forgets its own drafts**: a live snapshot this watcher wrote, that no
  commit is linked to and that no base uses, is deleted once a newer one
  is complete, so saving all day does not fill the database.

Indexing runs in a child process (the same command a person runs), so a
crash or a large repository's memory never takes the viewer down. Nothing
here knows a language or a framework: what changed is whatever the index
says.
"""

import asyncio
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

from deepthought.core.revisions import head_commit, is_commit

# How often the workspace is looked at, and how long it must stay still
# before it is indexed (an editor's save can write a file in several steps).
INTERVAL_SECONDS = 1.0
SETTLE_SECONDS = 0.4
# Saved files read alone at most (more is a checkout or a pull: the
# re-index follows).
READ_MOST = 50
# Files listed per status; the count is always given.
LISTED_FILES = 200


def _git(workspace, *arguments, timeout=30):
    """Git's output in ``workspace``, or None when Git fails there."""
    import subprocess

    environment = dict(os.environ, GIT_OPTIONAL_LOCKS="0", LC_ALL="C")
    try:
        result = subprocess.run(
            ["git", "-C", str(workspace), *arguments],
            capture_output=True,
            env=environment,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout if result.returncode == 0 else None


def watched_files(workspace):
    """The workspace's files as ``{relative path: (size, mtime_ns)}``: what
    Git tracks or would add (ignored files left out), or every file not
    under a dot folder outside a Git checkout."""
    root = Path(workspace)
    listed = _git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
    if listed is not None:
        names = sorted({n.decode() for n in listed.split(b"\0") if n})
    else:
        names = []
        for folder, dirs, files in os.walk(root):
            dirs[:] = sorted(d for d in dirs if not d.startswith("."))
            base = Path(folder).relative_to(root)
            names.extend(str(base / f) if str(base) != "." else f for f in files)
    seen = {}
    for name in names:
        try:
            stat = (root / name).stat()
        except OSError:
            continue  # Deleted (a deletion is a change: it leaves the map).
        seen[name] = (stat.st_size, stat.st_mtime_ns)
    return seen


def changed_between(before, after):
    """Paths added, removed or rewritten from one ``watched_files`` to the next."""
    return sorted(
        {p for p in before.keys() | after.keys() if before.get(p) != after.get(p)}
    )


def resolve_ref(workspace, ref):
    """The full commit ``ref`` (a branch, tag or commit) names, or None."""
    if not isinstance(ref, str) or not ref.strip() or ref.startswith("-"):
        return None
    output = _git(
        workspace, "rev-parse", "--verify", "--quiet", f"{ref.strip()}^{{commit}}"
    )
    commit = output.decode().strip() if output else None
    return commit if is_commit(commit) else None


def changed_since(workspace, commit):
    """Files the working copy changes from ``commit``: edited, added,
    deleted, and new files Git would add."""
    paths = set()
    diff = _git(workspace, "diff", "--name-only", "-z", commit, "--", ".")
    for output in (
        diff,
        _git(workspace, "ls-files", "-z", "--others", "--exclude-standard"),
    ):
        if output:
            paths.update(n.decode() for n in output.split(b"\0") if n)
    return sorted(paths)


def index_command(
    workspace,
    repo_url,
    *,
    previous=None,
    write=None,
    keys=None,
    replace=None,
    changed_only=False,
):
    """The ``deepthought-graph index`` command for one workspace: with
    ``keys``, the written records' keys are kept there; with ``replace``
    too, that snapshot is changed into the new one in place. With
    ``changed_only``, a code indexer whose kept index differs from the
    workspace in a few source files indexes just those again."""
    command = [
        sys.executable,
        "-m",
        "deepthought.apps.graph_cli",
        "index",
        str(workspace),
        "--repository-id",
        repo_url,
    ]
    if previous is not None and Path(previous).is_file():
        # The watcher wrote the artifact itself: it is read whatever its size.
        command += [
            "--previous-artifact",
            str(previous),
            "--max-artifact-bytes",
            str(max(1, Path(previous).stat().st_size)),
        ]
    if write is not None:
        command += ["--write-artifact", str(write)]
    if changed_only:
        command.append("--changed-only")
    if keys is not None:
        command += ["--record-keys", str(keys)]
        if replace is not None and Path(keys).is_file():
            command += ["--replace-snapshot", replace]
    return command


async def run_index(command):
    """Run one index command; its JSON report, or ValueError with the
    command's last error line."""
    process = await asyncio.create_subprocess_exec(
        *command,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    out, err = await process.communicate()
    if process.returncode != 0:
        lines = [
            line for line in err.decode(errors="replace").splitlines() if line.strip()
        ]
        raise ValueError(
            lines[-1] if lines else f"index exited with {process.returncode}"
        )
    report = json.loads(out.decode())
    if not report.get("snapshot_id"):
        raise ValueError("index named no snapshot")
    return report


class LiveWorkspace:
    """Watches ``workspace`` and keeps its live and base snapshots of
    ``repo_url`` (see the module text). ``index`` runs one index command
    (``run_index``), ``drop`` deletes one snapshot, ``commits`` lists the
    commits linked to a snapshot (None when it does not exist), and
    ``snapshot_of`` names a complete snapshot of a commit (or None); tests
    pass fakes."""

    def __init__(
        self,
        workspace,
        repo_url,
        *,
        drop,
        commits,
        snapshot_of,
        index=run_index,
        interval=INTERVAL_SECONDS,
        settle=SETTLE_SECONDS,
        scratch=None,
        held=None,
    ):
        self.workspace = Path(workspace).resolve()
        if not self.workspace.is_dir():
            raise ValueError(f"no such folder to watch: {workspace}")
        self.repo_url = repo_url
        self._index, self._drop = index, drop
        self._commits, self._snapshot_of = commits, snapshot_of
        self._held = held
        self.interval, self.settle = interval, settle
        self._scratch = Path(scratch or tempfile.mkdtemp(prefix="deepthought-live-"))
        self._artifact = self._scratch / "analysis.json"
        self._keys = self._scratch / "records.json"
        self._wake = asyncio.Event()
        self._lock = asyncio.Lock()
        self._seen = {}  # The files the live snapshot was indexed from.
        self._polled = {}  # The files at the last look.
        self._pending = []  # Saved since the running or last index began.
        self._indexing = None  # The running re-index.
        self._kept_reads = {}
        # Saved files read since the live snapshot was indexed
        # (``quick.read_saved``), and for which snapshot.
        self.read_since, self._read_for = {}, None
        self.read_version = 0
        self.read_seconds = None
        self._made = set()  # Live snapshots this watcher wrote.
        # The next index must be whole: a clean checkout is indexed to be
        # linked to its commit.
        self._whole = True
        self.version = 0
        self.state = "starting"
        self.error = None
        self.snapshot_id = None
        self.indexed_at = None
        self.seconds = None
        # How the last save was written: "in place" or "in full".
        self.written = None
        self.saved = []
        self.base = {
            "ref": "HEAD",
            "commit": None,
            "snapshot_id": None,
            "state": "starting",
            "error": None,
        }

    def status(self):
        """What the viewer shows about the live picture (``GET /api/live``)."""
        changed = (
            changed_since(self.workspace, self.base["commit"])
            if self.base["commit"]
            else []
        )
        return {
            "repo_url": self.repo_url,
            "workspace": self.workspace.name,
            "state": self.state,
            "error": self.error,
            "snapshot_id": self.snapshot_id,
            "version": self.version,
            "indexed_at": self.indexed_at,
            "seconds": self.seconds,
            "written": self.written,
            "saved": self.saved[:LISTED_FILES],
            # Saved files whose declarations are marked already, read alone
            # while the re-index catches up (``quick.py``).
            "read_since": {
                "version": self.read_version,
                "files": sorted(self.reads())[:LISTED_FILES],
                "count": len(self.reads()),
                "seconds": self.read_seconds,
            },
            "base": dict(self.base),
            "changed_files": changed[:LISTED_FILES],
            "changed_count": len(changed),
        }

    async def run(self):
        """Index now, then on every save, until cancelled."""
        try:
            await self._set_base(self.base["ref"])
            self._polled = await asyncio.to_thread(watched_files, self.workspace)
            self._pending = []
            await self._reindex(sorted(self._polled), seen=self._polled)
            while True:
                try:
                    await asyncio.wait_for(self._wake.wait(), self.interval)
                except asyncio.TimeoutError:
                    pass
                self._wake.clear()
                now = await asyncio.to_thread(watched_files, self.workspace)
                saved = changed_between(self._polled, now)
                if saved:
                    # Wait for the save to finish: the files must stay still.
                    await asyncio.sleep(self.settle)
                    later = await asyncio.to_thread(watched_files, self.workspace)
                    if later != now:
                        continue
                    self._polled = now
                    self._pending = sorted(set(self._pending) | set(saved))
                    # Marked within seconds; the re-index follows.
                    await self._read_saved()
                if self._pending and (self._indexing is None or self._indexing.done()):
                    pending, self._pending = self._pending, []
                    self._indexing = asyncio.ensure_future(
                        self._reindex(pending, seen=self._polled)
                    )
                if self.base["ref"] == "HEAD" and self.base["state"] != "indexing":
                    commit = await asyncio.to_thread(head_commit, self.workspace)
                    if commit and commit != self.base["commit"]:
                        await self._set_base("HEAD")
        finally:
            if self._indexing is not None:
                self._indexing.cancel()
            shutil.rmtree(self._scratch, ignore_errors=True)

    def reads(self):
        """``read_since`` while it still reads over the live snapshot."""
        return self.read_since if self._read_for == self.snapshot_id else {}

    async def _read_saved(self):
        """Read the files that differ from what the live snapshot was
        indexed from, when they are few (``quick.read_saved``)."""
        from .quick import read_saved

        snapshot = self.snapshot_id
        differ = changed_between(self._seen, self._polled)
        if snapshot is None or not differ or len(differ) > READ_MOST:
            reads = {}
        else:
            started = time.monotonic()
            reads = await asyncio.to_thread(
                read_saved,
                self.workspace,
                self.repo_url,
                [(path, self._polled.get(path)) for path in differ],
                kept=self._kept_reads,
            )
            self.read_seconds = round(time.monotonic() - started, 2)
        if snapshot != self.snapshot_id:
            return
        if reads != self.reads():
            self.read_version += 1
        self.read_since, self._read_for = reads, snapshot

    def touch(self):
        """Look at the workspace now (a host that knows a file was saved)."""
        self._wake.set()

    async def compare_with(self, ref):
        """Make ``ref`` (``HEAD``, a branch, tag or commit) the base. Returns
        the status at once; indexing a commit not yet indexed goes on in the
        background."""
        commit = await asyncio.to_thread(resolve_ref, self.workspace, ref)
        if commit is None:
            raise ValueError(f"no commit named {ref!r} in this workspace")
        ref = ref.strip()
        old = self.base["snapshot_id"]
        self.base = {
            "ref": ref,
            "commit": commit,
            "snapshot_id": None,
            "state": "indexing",
            "error": None,
        }
        task = asyncio.ensure_future(self._set_base(ref, commit, old))
        task.add_done_callback(lambda t: t.cancelled() or t.exception())
        return self.status()

    async def _reindex(self, saved, seen=None):
        async with self._lock:
            seen = (
                seen
                if seen is not None
                else await asyncio.to_thread(watched_files, self.workspace)
            )
            self.state, self.saved = "indexing", saved
            started = time.monotonic()
            # A save changes the last live snapshot into the new one in
            # place when nothing else needs it: only the records that
            # changed are written.
            replace = (
                self.snapshot_id
                if self.snapshot_id and await self._disposable(self.snapshot_id)
                else None
            )
            try:
                report = await self._index(
                    index_command(
                        self.workspace,
                        self.repo_url,
                        previous=self._artifact,
                        write=self._artifact,
                        keys=self._keys,
                        replace=replace,
                        # A save is indexed quickly, from the files it changed.
                        changed_only=not self._whole,
                    )
                )
            except Exception as error:  # noqa: BLE001 -- shown to the person
                self.state, self.error = "failed", str(error)
                return
            self._whole = False
            self._seen = seen
            self.seconds = round(time.monotonic() - started, 1)
            self.indexed_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            previous, snapshot = self.snapshot_id, report["snapshot_id"]
            self.written = "in place" if report.get("replaced") else "in full"
            if report.get("replaced"):
                self._made.discard(report["replaced"])
            if previous != snapshot:
                if await self._commits(snapshot) == []:
                    self._made.add(snapshot)
                self.snapshot_id = snapshot
                self.version += 1
                await self._forget(previous)
            linked = (report.get("source_revision") or {}).get("linked")
            if linked and self.base["ref"] == "HEAD" and not self.base["snapshot_id"]:
                self.base.update(snapshot_id=snapshot, state="ready", error=None)
            self.state, self.error = "ready", None
            # What the new snapshot does not hold yet is read over it again.
            await self._read_saved()
            self._wake.set()

    async def _disposable(self, snapshot):
        """Whether ``snapshot`` is a live snapshot this watcher wrote that
        nothing else needs: not the base, linked to no commit, and held by
        nothing else in the store (a plan made on it)."""
        return (
            snapshot in self._made
            and snapshot != self.base["snapshot_id"]
            and not await self._commits(snapshot)
            and not (self._held is not None and await self._held(snapshot))
        )

    async def _forget(self, snapshot):
        """Delete a live snapshot this watcher wrote once nothing uses it."""
        if snapshot != self.snapshot_id and await self._disposable(snapshot):
            self._made.discard(snapshot)
            await self._drop(snapshot)

    async def _set_base(self, ref, commit=None, old=None):
        if commit is None:
            commit = await asyncio.to_thread(resolve_ref, self.workspace, ref)
            old = self.base["snapshot_id"]
            self.base = {
                "ref": ref,
                "commit": commit,
                "snapshot_id": None,
                "state": "indexing",
                "error": None,
            }
        if commit is None:
            # Not a Git checkout, or a repository with no commit yet.
            self.base["state"] = "none"
            return
        found = await self._snapshot_of(commit)
        if found is None and commit == await asyncio.to_thread(
            head_commit, self.workspace
        ):
            if not await asyncio.to_thread(changed_since, self.workspace, commit):
                # A clean working copy is its commit: indexing it whole
                # links it.
                self._whole = True
                self._pending = sorted(self._polled)
                self._wake.set()
                return
        if found is None:
            try:
                found = await self._index_commit(commit)
            except Exception as error:  # noqa: BLE001 -- shown to the person
                if self.base["commit"] == commit:
                    self.base.update(state="failed", error=str(error))
                return
        if self.base["commit"] == commit:
            self.base.update(snapshot_id=found, state="ready")
            await self._forget(old)

    async def _index_commit(self, commit):
        """Index ``commit`` from a temporary worktree; its snapshot."""
        tree = self._scratch / f"base-{commit[:12]}"
        if (
            _git(
                self.workspace,
                "worktree",
                "add",
                "--detach",
                "--force",
                str(tree),
                commit,
            )
            is None
        ):
            raise ValueError(f"could not check out {commit[:12]}")
        try:
            report = await self._index(index_command(tree, self.repo_url))
        finally:
            _git(self.workspace, "worktree", "remove", "--force", str(tree))
            shutil.rmtree(tree, ignore_errors=True)
            _git(self.workspace, "worktree", "prune")
        return report["snapshot_id"]


def for_store(driver, database, workspace, repo_url, **options):
    """A ``LiveWorkspace`` whose snapshots live in the store ``driver`` reaches."""
    from deepthought.storage.graph.writer import GraphWriter

    writer = GraphWriter(driver, database=database, bulk_import=False)

    async def commits(snapshot_id):
        async with driver.session(
            database=database, default_access_mode="READ"
        ) as session:
            result = await session.run(
                "MATCH (s:AnalysisSnapshot {repo_url:$repo_url,snapshot_id:$snapshot_id,"
                "status:'complete'}) RETURN coalesce(s.source_commits,[]) AS commits",
                repo_url=repo_url,
                snapshot_id=snapshot_id,
            )
            row = await result.single()
            return list(row["commits"]) if row else None

    async def snapshot_of(commit):
        async with driver.session(
            database=database, default_access_mode="READ"
        ) as session:
            result = await session.run(
                "MATCH (s:AnalysisSnapshot {repo_url:$repo_url,status:'complete'}) "
                "WHERE $commit IN coalesce(s.source_commits,[]) "
                "RETURN s.snapshot_id AS snapshot_id ORDER BY s.completed_at DESC LIMIT 1",
                repo_url=repo_url,
                commit=commit,
            )
            row = await result.single()
            return row["snapshot_id"] if row else None

    async def held(snapshot_id):
        # A plan made on a live snapshot keeps it: the plan is checked
        # against the snapshot it was made on.
        async with driver.session(
            database=database, default_access_mode="READ"
        ) as session:
            result = await session.run(
                "MATCH (l:Layer {repo_url:$repo_url,base:$snapshot_id}) "
                "RETURN count(l) AS plans",
                repo_url=repo_url,
                snapshot_id=snapshot_id,
            )
            row = await result.single()
        return bool(row and row["plans"])

    async def drop(snapshot_id):
        await writer.drop(repo_url, snapshot_id)

    return LiveWorkspace(
        workspace,
        repo_url,
        drop=drop,
        commits=commits,
        snapshot_of=snapshot_of,
        held=held,
        **options,
    )
