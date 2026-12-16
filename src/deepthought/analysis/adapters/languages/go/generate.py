"""``//go:generate`` directives as code generators for the refactor tool.

A Go repository declares how a file's code is generated in a
``//go:generate`` comment (https://pkg.go.dev/cmd/go#hdr-Generate_Go_files_by_processing_source):
the command and the files it reads, such as an OpenAPI spec for
oapi-codegen or a .proto for protoc. Each directive is a generation whose
inputs are the files its arguments name (relative to the directive's
directory), and which runs as ``go generate`` runs it, alone.
"""

import os
import re
import shlex
from pathlib import Path

from deepthought.analysis.tools.refactor.contributions import CodeGenerator, Generation

_DIRECTIVE = re.compile(r"^//go:generate\s+(.+)$")
_SKIPPED = {"vendor", "node_modules", "testdata", ".git"}


def directives(root):
    """Each ``(file, directive text)`` in the Go files under ``root``."""
    root = Path(root)
    for directory, folders, files in os.walk(root):
        folders[:] = sorted(
            f for f in folders if f not in _SKIPPED and not f.startswith(".")
        )
        for name in sorted(files):
            if not name.endswith(".go"):
                continue
            path = Path(directory) / name
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if "//go:generate" not in text:
                continue
            for line in text.splitlines():
                found = _DIRECTIVE.match(line.strip())
                if found:
                    yield path.relative_to(root).as_posix(), found.group(1)


def _quote(text):
    """``text`` as a Go regular expression that matches only itself (RE2
    rejects escapes of letters and spaces, so only metacharacters are)."""
    return re.sub(r"([\\.+*?()|\[\]{}^$])", r"\\\1", text)


def find(root):
    out = []
    for file, directive in directives(root):
        folder = Path(file).parent
        try:
            words = shlex.split(directive)
        except ValueError:
            continue
        inputs = []
        for word in words[1:]:
            value = (
                word.split("=", 1)[1] if word.startswith("-") and "=" in word else word
            )
            if value.startswith("-") or not value:
                continue
            candidate = os.path.normpath(folder / value).replace(os.sep, "/")
            if (Path(root) / candidate).exists() and not candidate.startswith(".."):
                inputs.append(candidate)
        if not inputs:
            continue
        out.append(
            Generation(
                tool=f"go generate ({words[0]})",
                config=file,
                inputs=tuple(inputs),
                command=(
                    "go",
                    "generate",
                    "-run",
                    rf"^//go:generate\s+{_quote(directive)}$",
                    "./" + file,
                ),
            )
        )
    return out


GENERATOR = CodeGenerator(tool="go generate", find=find)
