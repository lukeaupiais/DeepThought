"""gofmt, the formatter the refactor tool reformats edited Go with.

Go code is kept in gofmt's style by convention; the refactor tool still
only reformats a file gofmt left unchanged before the edits.
"""

import shutil
import subprocess
from pathlib import Path

from deepthought.analysis.tools.refactor.contributions import Formatter

TIMEOUT = 120


def _gofmt():
    found = shutil.which("gofmt")
    if found:
        return found
    go = shutil.which("go")
    if go is None:
        return None
    beside = Path(go).resolve().parent / "gofmt"
    return str(beside) if beside.is_file() else None


def _format(root, path, text):
    gofmt = _gofmt()
    if gofmt is None:
        return None
    run = subprocess.run(
        [gofmt],
        cwd=str(root),
        input=text,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=TIMEOUT,
        check=False,
    )
    return run.stdout if run.returncode == 0 else None


FORMATTER = Formatter(tool="gofmt", suffixes=(".go",), format=_format)
