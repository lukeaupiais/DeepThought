"""Files a repository's history changed together.

Read from version control, not from the code: ``git log`` over the most
recent commits of the workspace, merges left out. Two files that one commit
changed are tied by that commit; a commit that changed many files says
little about any two of them, so each pair it holds counts
``1 / (files - 1)``, and commits past ``WIDEST`` files (mass renames,
formatting sweeps, vendored drops) count nothing. Each file keeps its
``KEPT`` strongest partners. The ties order places a change already
reaches; they never link code by themselves.
"""

from __future__ import annotations

import subprocess
from collections import Counter, defaultdict

COMMITS = 2000
WIDEST = 50
KEPT = 10
_MARK = "\x1e"


def read_commits(workspace, limit=COMMITS, timeout=120):
    """[[path]] the latest ``limit`` non-merge commits changed, newest
    first, paths relative to ``workspace`` and only those under it; None
    when the workspace is not in a git work tree or git fails."""
    try:
        done = subprocess.run(
            [
                "git",
                "-C",
                str(workspace),
                "log",
                "--no-merges",
                "--no-renames",
                "--relative",
                f"-n{int(limit)}",
                "--name-only",
                "--format=%x1e",
            ],
            capture_output=True,
            check=False,
            text=True,
            errors="replace",
            timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    return [
        [line for line in chunk.splitlines() if line.strip()]
        for chunk in done.stdout.split(_MARK)
        if chunk.strip()
    ]


def changed_together(commits, present, widest=WIDEST, kept=KEPT):
    """{(file, partner): (weight, commits)} for files in ``present``, each
    file's ``kept`` strongest partners, weight rounded to 4 places. A pair
    appears once per direction it is kept in."""
    weight = defaultdict(Counter)
    count = defaultdict(Counter)
    for files in commits:
        if len(set(files)) > widest:
            continue
        share = 1.0 / max(len(set(files)) - 1, 1)
        files = sorted({f for f in files if f in present})
        if len(files) < 2:
            continue
        for a in files:
            for b in files:
                if a != b:
                    weight[a][b] += share
                    count[a][b] += 1
    ties = {}
    for a, partners in weight.items():
        best = sorted(partners.items(), key=lambda kv: (-kv[1], kv[0]))[:kept]
        for b, w in best:
            ties[(a, b)] = (round(w, 4), count[a][b])
    return ties
