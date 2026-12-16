"""Which folders a walk of a repository's own files enters."""

from pathlib import Path

# Folders that hold tools, environments or installed dependencies, never
# the repository's own code.
SKIPPED_DIRECTORIES = frozenset({".git", ".venv", "node_modules", "__pycache__"})


def is_go_vendor(path):
    """Whether ``path`` is a Go module's vendor directory: one named
    ``vendor`` holding the ``modules.txt`` that ``go mod vendor`` writes. It
    holds copies of the module's dependencies, not code of the repository."""
    path = Path(path)
    return path.name == "vendor" and (path / "modules.txt").is_file()


def kept_directories(directory, dirs):
    """The subdirectories of ``directory`` a walk of the repository's own
    files enters, sorted: neither one of ``SKIPPED_DIRECTORIES`` nor a Go
    vendor directory."""
    return sorted(
        d
        for d in dirs
        if d not in SKIPPED_DIRECTORIES and not is_go_vendor(Path(directory) / d)
    )
