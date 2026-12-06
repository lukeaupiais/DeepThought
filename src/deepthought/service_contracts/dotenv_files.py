"""Environment variables set by dotenv files beside the code.

Code no deployment runs (a frontend built by a bundler, a service started
from its directory) takes its variables from the ``.env`` files of its
directory, the convention dotenv loaders and bundlers share: ``.env`` is
read in every mode, ``.env.<mode>`` in that mode, and a ``.local`` file
overrides its counterpart. Each mode the files name is one environment the
code may run in (``deployed.Deployed``); ``.env.test`` is the environment
of the tests. Example files (``.env.example``, ``.env.sample``,
``.env.template``) document the variables to set: a directory's examples
are read only when it has no other dotenv file.
"""

from dataclasses import replace
import os
from pathlib import Path, PurePosixPath
import re

from .deployed import Deployed

_NAME = re.compile(r"^\.env((?:\.[A-Za-z0-9_-]+)*)$")
_EXAMPLES = {"example", "sample", "template", "tpl", "tmpl", "dist", "defaults"}
# Suffixes of copies that are not dotenv text: encrypted, backed up,
# patches, templates of another tool, other formats.
_NOT_DOTENV = {
    "enc",
    "gpg",
    "age",
    "sops",
    "vault",
    "asc",
    "bak",
    "backup",
    "orig",
    "old",
    "swp",
    "tmp",
    "patch",
    "diff",
    "hbs",
    "j2",
    "jinja",
    "jinja2",
    "erb",
    "tera",
    "mustache",
    "json",
    "yml",
    "yaml",
    "toml",
    "txt",
    "md",
    "sh",
    "py",
    "js",
    "ts",
}
_SKIPPED_DIRECTORIES = {".git", "node_modules", "vendor", "__pycache__", ".venv"}
_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_.]*)\s*=\s*(.*?)\s*$")


def _value(raw):
    """A dotenv value's text, None when it is not literal (it expands
    another variable)."""
    if raw[:1] in ("'", '"'):
        quote = raw[0]
        end = raw.find(quote, 1)
        if end < 0:
            return None
        text = raw[1:end]
        if quote == '"' and "$" in text:
            return None
        return text
    text = re.split(r"\s+#", raw, maxsplit=1)[0].strip()
    if "$" in text:
        return None
    return text


def _read(path):
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return []
    found = []
    for line in lines:
        match = _LINE.match(line)
        if match:
            found.append((match.group(1), _value(match.group(2))))
    return found


def _kind(name):
    """(mode or None, local, example) of a dotenv file name, None when it
    is not a plain dotenv file (an encrypted copy, a patch, a template of
    another tool)."""
    match = _NAME.match(name)
    if match is None:
        return None
    parts = [p for p in match.group(1).split(".") if p]
    if any(p.lower() in _NOT_DOTENV for p in parts):
        return None
    # ``.env.example`` and its mode or local copies (``.env.example.local``,
    # ``.env.local.example``) document variables, wherever the word stands.
    example = any(p.lower() in _EXAMPLES for p in parts)
    parts = [p for p in parts if p.lower() not in _EXAMPLES]
    local = bool(parts) and parts[-1] == "local"
    if local:
        parts = parts[:-1]
    if len(parts) > 1:
        return None
    mode = parts[0] if parts else None
    if mode is not None and not mode.isalpha():
        return None
    return mode, local, example


def dotenv_units(root):
    """Deployed units, one per mode, of each directory holding dotenv
    files."""
    root = Path(root)
    by_directory = {}
    for directory, directories, files in os.walk(root):
        directories[:] = [d for d in directories if d not in _SKIPPED_DIRECTORIES]
        for name in files:
            kind = _kind(name)
            if kind is not None:
                relative = Path(directory).relative_to(root).as_posix()
                by_directory.setdefault("" if relative == "." else relative, []).append(
                    (name, *kind)
                )
    units = []
    for directory, found in sorted(by_directory.items()):
        real = [f for f in found if not f[3]]
        chosen = real or found
        modes = sorted({mode for _, mode, _, _ in chosen if mode is not None})
        for mode in modes or [None]:
            environment, sources = {}, {}
            # Later files override earlier ones.
            order = sorted(
                (f for f in chosen if f[1] in (None, mode)),
                key=lambda f: (f[1] is not None, f[2]),
            )
            for name, _, _, example in order:
                path = root / directory / name
                for key, value in _read(path):
                    environment[key] = value
                    sources[key] = (str(PurePosixPath(directory) / name), example)
            label = str(PurePosixPath(directory) / f".env{'.' + mode if mode else ''}")
            units.append(
                Deployed(
                    label=label,
                    name="",
                    context=directory,
                    hosts=(),
                    environment=tuple(sorted(environment.items())),
                    tests=mode == "test",
                    from_files=tuple(
                        (key, *sources[key]) for key in sorted(environment)
                    ),
                )
            )
    return units


# An environment the repository does not show: a variable read there holds
# unknown text (environment_reads.environment_value).
UNSEEN = Deployed(label="", name="", context="", hosts=(), environment=())


def with_dotenv(units, dotenv):
    """The environments code runs in: each of ``units`` (the deployments
    running it) with the variables it leaves unset taken from each of
    ``dotenv`` (the dotenv units of its directory), as dotenv loaders set
    only variables the process does not have; where no deployment runs
    it, ``dotenv`` and an environment not seen (UNSEEN)."""
    if not dotenv:
        return units
    if not units:
        # No deployment the repository holds runs the code: the files are
        # its local defaults, and where it runs is not seen.
        return [*dotenv, UNSEEN]
    found = []
    for unit in units:
        own = {key for key, _ in unit.environment}
        for loaded in dotenv:
            if loaded.tests and not unit.tests:
                continue
            environment = unit.environment + tuple(
                (k, v) for k, v in loaded.environment if k not in own
            )
            from_files = unit.from_files + tuple(
                f for f in loaded.from_files if f[0] not in own
            )
            found.append(replace(unit, environment=environment, from_files=from_files))
    return found or units
