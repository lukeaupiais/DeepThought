"""The directory where the engine keeps what it builds and installs between
runs: ``$DEEPTHOUGHT_CACHE``, else ``$XDG_CACHE_HOME/deepthought``, else
``~/.cache/deepthought``."""

import os
from pathlib import Path


def cache_directory(environ=None):
    """The engine's cache directory, read from ``environ`` (the process
    environment by default)."""
    environ = os.environ if environ is None else environ
    configured = environ.get("DEEPTHOUGHT_CACHE")
    if configured:
        return Path(configured)
    base = environ.get("XDG_CACHE_HOME") or Path.home() / ".cache"
    return Path(base) / "deepthought"
