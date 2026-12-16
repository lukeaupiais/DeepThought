"""Black, the formatter the refactor tool reformats edited Python with.

Black reads the project's own settings (``[tool.black]`` in the
pyproject.toml nearest the file), found from the file's path. The refactor
tool only reformats a file black left unchanged before the edits, so a
project formatted another way, or with another black style, keeps the
engine's text.
"""

import subprocess
import sys

from deepthought.analysis.tools.refactor.contributions import Formatter

TIMEOUT = 120


def _black(root, path, text):
    try:
        import black  # noqa: F401 - only to know it is installed
    except ImportError:
        return None
    run = subprocess.run(
        [sys.executable, "-m", "black", "--quiet", "--stdin-filename", path, "-"],
        cwd=str(root),
        input=text,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=TIMEOUT,
        check=False,
    )
    return run.stdout if run.returncode == 0 else None


FORMATTER = Formatter(tool="black", suffixes=(".py", ".pyi"), format=_black)
