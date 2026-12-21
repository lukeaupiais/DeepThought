"""Source files of the packages a run installed for the repository.

Indexing installs the workspace's dependencies once per run into a packages
directory (``scip.indexers.prepare_once``): Python distributions under
``python-environment/site-packages``. A framework plugin that an
application mounts (a URLconf it includes, a router it adds) declares its
routes there, so route readers look up a module the repository names in
that tree when the repository does not hold it.
"""

from pathlib import Path


class InstalledPackages:
    """The installed packages of one run, or none (``directory`` None)."""

    def __init__(self, directory):
        self._site = None
        if directory is not None:
            site = Path(directory) / "python-environment" / "site-packages"
            if site.is_dir():
                self._site = site

    def python_module(self, dotted):
        """(path relative to site-packages, content bytes) of the installed
        module a dotted name names, or None."""
        if self._site is None or not dotted or dotted.startswith("."):
            return None
        parts = dotted.split(".")
        if not all(part.isidentifier() for part in parts):
            return None
        for relative in ("/".join(parts) + ".py", "/".join(parts) + "/__init__.py"):
            path = self._site / relative
            if path.is_file():
                try:
                    return relative, path.read_bytes()
                except OSError:
                    return None
        return None


NO_PACKAGES = InstalledPackages(None)
