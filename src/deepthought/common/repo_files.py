"""Opening a repository's files without following links out of it.

A walk opens each file with ``O_NOFOLLOW`` so that no link leads a read
outside the repository. A tracked link whose target is a regular file of
the same repository (``ui/tsconfig.json -> src/app/tsconfig.json``) is read
as that target instead; a link that leaves the repository, dangles or names
something other than a regular file raises ``LinkOutsideRepository``.
"""

import errno
import os
from pathlib import Path, PurePosixPath

# The Diagnostic code of a link a walk does not read.
LINK_OUTSIDE = "symlink_outside_repository"

_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK


class LinkOutsideRepository(OSError):
    """A link whose target is not a regular file inside the repository."""


def open_without_links(root_fd, relative):
    """Open ``relative`` under the directory ``root_fd`` one component at a
    time, following no link."""
    directory = os.dup(root_fd)
    try:
        parts = relative.split("/")
        for part in parts[:-1]:
            child = os.open(
                part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory
            )
            os.close(directory)
            directory = child
        return os.open(parts[-1], _FLAGS, dir_fd=directory)
    finally:
        os.close(directory)


def link_target(root, relative):
    """The repository path a link at ``relative`` resolves to, when every
    step stays inside ``root`` and ends at a regular file; else None."""
    base = os.path.realpath(root)
    target = os.path.realpath(os.path.join(base, relative))
    if target == base or os.path.commonpath((base, target)) != base:
        return None
    if not os.path.isfile(target):
        return None
    return PurePosixPath(Path(target).relative_to(base)).as_posix()


def open_repository_file(root, relative, *, name=None, directory_fd=None):
    """A read-only descriptor of the repository file ``relative``. A link
    is followed only to a regular file inside the repository (raising
    ``LinkOutsideRepository`` otherwise); ``name`` and ``directory_fd``
    open it relative to an open directory, as a walk does."""
    try:
        if directory_fd is not None:
            return os.open(name, _FLAGS, dir_fd=directory_fd)
        root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            return open_without_links(root_fd, relative)
        finally:
            os.close(root_fd)
    except OSError as exc:
        if exc.errno != errno.ELOOP:
            raise
    target = link_target(root, relative)
    if target is None:
        raise LinkOutsideRepository(
            errno.ELOOP,
            "A link to something other than a file of this repository is not read",
            relative,
        )
    root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        return open_without_links(root_fd, target)
    finally:
        os.close(root_fd)
