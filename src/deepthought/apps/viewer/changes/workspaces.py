"""Open a host's workspace in the viewer, indexing it the first time.

An editor or a code page that frames the viewer (the embedded shell) knows
which folder is open, not which repository id it was indexed under. It asks
``GET /api/workspace?path=DIR``; ``Workspaces`` answers with the repository
the folder is, and indexes it into the graph when the graph has no snapshot
of it yet:

- **which repository**: a Git checkout is named after its main checkout's
  folder, so every worktree of a repository (an agent's, a review's) shows
  the same system; a folder outside Git is named after itself;
- **which folders**: only folders under the roots given with
  ``view --workspaces DIR``, so a page cannot have the viewer read or index
  anything else;
- **indexing**: one ``deepthought-graph index`` run per repository, in a
  child process as ``changes/live.py`` runs it, while the page shows that it
  is indexing. Its source is then read for the code pane.

Nothing here knows a language or a framework.
"""

import asyncio
import subprocess
from pathlib import Path

from .live import index_command, run_index


def repository_name(folder):
    """The repository id a folder is shown as: the folder name of its Git
    main checkout, else its own name."""
    folder = Path(folder)
    try:
        result = subprocess.run(
            [
                "git",
                "-C",
                str(folder),
                "rev-parse",
                "--path-format=absolute",
                "--git-common-dir",
            ],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        result = None
    if result is not None and result.returncode == 0:
        common = Path(result.stdout.strip())
        if common.name == ".git" and common.parent.name:
            return common.parent.name
    return folder.name


class Workspaces:
    """The workspaces a host may open, under ``roots``. ``repositories``
    lists the repository ids with a complete snapshot (async), ``sources``
    is the viewer's {repository: folder} map for the code pane, and
    ``index`` runs one index command (``run_index``); tests pass fakes."""

    def __init__(
        self, roots, *, repositories, sources, index=run_index, name=repository_name
    ):
        self.roots = [Path(r).expanduser().resolve() for r in roots]
        for root in self.roots:
            if not root.is_dir():
                raise ValueError(f"--workspaces {root}: not a directory")
        self._repositories = repositories
        self._sources = sources
        self._index = index
        self._name = name
        self._jobs = {}  # repository -> {"state", "error", "task"}

    def folder(self, path):
        """``path`` as a folder under one of the roots, or ValueError."""
        if not self.roots:
            raise PermissionError("the viewer was started without --workspaces")
        folder = Path(path).expanduser().resolve()
        if not any(folder == r or folder.is_relative_to(r) for r in self.roots):
            raise PermissionError(
                f"{path} is not under a folder given with --workspaces"
            )
        if not folder.is_dir():
            raise ValueError(f"no such folder: {path}")
        return folder

    async def open(self, path, retry=False):
        """``{"repo", "state", "error"}`` for the workspace at ``path``:
        ``ready`` when the graph has it, else ``indexing`` (started now if
        it was not already) or ``failed``; ``retry`` indexes a failed one
        again."""
        folder = self.folder(path)
        repo = await asyncio.to_thread(self._name, folder)
        self._sources.setdefault(repo, folder)
        if repo in set(await self._repositories()):
            return {"repo": repo, "state": "ready", "error": None}
        job = self._jobs.get(repo)
        if job is None or (retry and job["state"] == "failed"):
            job = {"state": "indexing", "error": None}
            job["task"] = asyncio.ensure_future(self._run(job, folder, repo))
            self._jobs[repo] = job
        return {"repo": repo, "state": job["state"], "error": job["error"]}

    async def _run(self, job, folder, repo):
        try:
            await self._index(index_command(folder, repo))
            job["state"] = "ready"
        except Exception as error:  # noqa: BLE001 - shown to the person
            job["state"], job["error"] = "failed", str(error) or type(error).__name__
