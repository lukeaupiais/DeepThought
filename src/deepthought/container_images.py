"""Container images a repository's build configuration builds, the packages
each image ships, and the code that names an image to run it.

Leeway (``BUILD.yaml``) declares an image as a package of ``type: docker``:
``config.image`` lists the references it is pushed as
(``${imageRepoBase}/supervisor:${version}``) and ``deps`` the packages whose
build outputs its Dockerfile copies in (``components/supervisor:app``, or
``:app`` in the same file). An image is named by its repository path after
the registry and any ``${...}`` part, without tag: ``supervisor``,
``ide/code``.

A program that starts an image builds its reference from configuration, so
the reference is in code, not in a manifest: Gitpod's installer holds
``SupervisorImage = "supervisor"`` and ``Image = "ide/code"``. A constant
whose name contains ``Image`` and whose string value is an image's name
(or, for a value without ``/``, the last segment of exactly one image's
name) names it.
"""

from dataclasses import dataclass
import os
from pathlib import Path, PurePosixPath
import re

BUILD_FILE = "BUILD.yaml"
SKIPPED = frozenset(
    {".git", ".venv", "node_modules", "__pycache__", "vendor", "testdata", "dist"}
)
# ``const SupervisorImage = "supervisor"``, ``Image = "ide/code"`` in a Go
# const block, ``export const fooImage: string = 'x'``.
_CONSTANT = re.compile(
    r"""^\s*(?:export\s+)?(?:const\s+|var\s+|let\s+)?"""
    r"""(?P<name>[A-Za-z_]\w*)\s*(?::\s*\w+\s*|\s+string\s*)?=\s*"""
    r"""(?P<quote>["'`])(?P<value>[A-Za-z0-9][A-Za-z0-9._/-]*)(?P=quote)\s*;?\s*$"""
)
_SOURCE_SUFFIXES = (".go", ".ts", ".js", ".py")


@dataclass(frozen=True)
class Image:
    # The BUILD.yaml declaring it, the package, and the package's line.
    manifest: str
    package: str
    name: str
    line: int | None
    references: tuple
    # Repository-relative directories of the packages it ships.
    ships: tuple
    # Repository-relative directories of sources the image's build copies
    # in itself (``srcs`` globs, Dockerfile COPY/ADD from the context): the
    # packages under them are built into it.
    sources: tuple = ()


@dataclass(frozen=True)
class ImageName:
    file: str
    line: int
    constant: str
    value: str


def image_path(reference):
    """``${imageRepoBase}/ide/code:${version}`` is ``ide/code``; None when
    no fixed name is left."""
    reference = reference.split("@", 1)[0]
    head, slash, tail = reference.rpartition("/")
    tail = tail.split(":", 1)[0]
    segments = (head.split("/") if slash else []) + [tail]
    kept = []
    for segment in segments:
        if "${" in segment or "{{" in segment or "." in segment or ":" in segment:
            # A registry host, or a part the build fills in.
            kept = []
            continue
        kept.append(segment)
    name = "/".join(kept)
    return name or None


_COPY = re.compile(r"^\s*(?:COPY|ADD)\s+(?P<rest>.*)$", re.IGNORECASE)


def _glob_directory(pattern):
    """``plugins/**`` is ``plugins``; None for a pattern with no fixed
    directory."""
    fixed = []
    for part in pattern.strip().strip("/").split("/"):
        if any(c in part for c in "*?[{"):
            break
        fixed.append(part)
    else:
        # A file pattern names its directory.
        fixed = fixed[:-1]
    return "/".join(p for p in fixed if p not in ("", ".")) or None


def dockerfile_sources(text):
    """The context paths a Dockerfile's COPY and ADD instructions copy in
    (not those from another stage or image, nor URLs)."""
    lines, current = [], ""
    for raw in text.splitlines():
        if raw.rstrip().endswith("\\"):
            current += raw.rstrip()[:-1] + " "
            continue
        lines.append(current + raw)
        current = ""
    found = []
    for line in lines:
        match = _COPY.match(line)
        if not match:
            continue
        rest = match["rest"].strip()
        if rest.startswith("["):
            try:
                import json

                args = [str(a) for a in json.loads(rest)]
            except ValueError:
                continue
        else:
            args = rest.split()
        if any(a.startswith("--from") for a in args):
            continue
        args = [a for a in args if not a.startswith("--")]
        for source in args[:-1]:
            if "://" in source or "$" in source:
                continue
            found.append(source)
    return found


def _walk(root):
    for directory, dirs, names in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in SKIPPED and not d.startswith("."))
        relative = Path(directory).relative_to(root).as_posix()
        for name in sorted(names):
            yield ("" if relative == "." else relative + "/") + name


def _join(directory, path):
    joined = PurePosixPath(directory or ".") / path
    parts = []
    for part in joined.parts:
        if part == "..":
            if not parts:
                return None
            parts.pop()
        elif part != ".":
            parts.append(part)
    return "/".join(parts) or None


def leeway_images(root, keep=None):
    """([Image], diagnostics) for every ``type: docker`` package of the
    ``BUILD.yaml`` files under ``root`` (those ``keep(path)`` accepts)."""
    try:
        import yaml
    except ImportError:
        return [], []
    root = Path(root)
    images, diagnostics = [], []
    for path in _walk(root):
        if PurePosixPath(path).name != BUILD_FILE or (keep and not keep(path)):
            continue
        try:
            text = (root / path).read_text("utf-8")
            document = yaml.safe_load(text)
        except (OSError, UnicodeDecodeError, yaml.YAMLError):
            diagnostics.append((path, "BUILD.yaml could not be read"))
            continue
        if not isinstance(document, dict):
            continue
        directory = PurePosixPath(path).parent.as_posix()
        directory = "" if directory == "." else directory
        lines = text.splitlines()
        for package in document.get("packages") or ():
            if not isinstance(package, dict) or package.get("type") != "docker":
                continue
            config = package.get("config") or {}
            references = config.get("image") or ()
            if isinstance(references, str):
                references = [references]
            names = sorted(
                {
                    n
                    for r in references
                    if isinstance(r, str)
                    for n in [image_path(r)]
                    if n
                }
            )
            ships = set()
            for dep in package.get("deps") or ():
                if not isinstance(dep, str) or ":" not in dep:
                    continue
                where = dep.rsplit(":", 1)[0]
                ships.add(directory if where == "" else where.strip("/"))
            sources = set()
            for pattern in package.get("srcs") or ():
                if isinstance(pattern, str) and _glob_directory(pattern):
                    sources.add(_join(directory, _glob_directory(pattern)))
            dockerfile = config.get("dockerfile") or "Dockerfile"
            try:
                text = (root / directory / str(dockerfile)).read_text("utf-8")
            except (OSError, UnicodeDecodeError, ValueError):
                text = ""
            for source in dockerfile_sources(text):
                # A dependency's build output (``components-x--app``) is
                # in deps already.
                head = source.strip("./").split("/", 1)[0]
                if "--" in head:
                    continue
                fixed = _glob_directory(source + "/x") if source else None
                if fixed:
                    sources.add(_join(directory, fixed))
                elif source.strip() in (".", "./"):
                    sources.add(directory)
            label = str(package.get("name"))
            line = next(
                (
                    i + 1
                    for i, current in enumerate(lines)
                    if re.match(
                        r"\s*-\s*name:\s*['\"]?" + re.escape(label) + r"\b", current
                    )
                ),
                None,
            )
            for name in names:
                images.append(
                    Image(
                        path,
                        label,
                        name,
                        line,
                        tuple(sorted(r for r in references if isinstance(r, str))),
                        tuple(sorted(ships)),
                        tuple(sorted(d for d in sources if d is not None)),
                    )
                )
    return images, diagnostics


def image_names(root, images, keep=None, max_file_bytes=500_000):
    """[ImageName] for the constants under ``root`` that name one of
    ``images`` (see the module docstring)."""
    full = {image.name for image in images}
    last = {}
    for name in full:
        last.setdefault(name.rsplit("/", 1)[-1], set()).add(name)
    root = Path(root)
    found = []
    for path in _walk(root):
        if not path.endswith(_SOURCE_SUFFIXES) or path.endswith(".d.ts"):
            continue
        if path.endswith(("_test.go", ".test.ts", ".spec.ts")) or (
            keep and not keep(path)
        ):
            continue
        try:
            with open(root / path, "rb") as source:
                content = source.read(max_file_bytes + 1)
        except OSError:
            continue
        if len(content) > max_file_bytes or b"Image" not in content:
            continue
        for number, line in enumerate(content.decode("utf-8", "replace").splitlines()):
            if "Image" not in line:
                continue
            match = _CONSTANT.match(line)
            if not match or "Image" not in match["name"]:
                continue
            value = match["value"]
            if value in full:
                named = value
            elif "/" not in value and len(last.get(value, ())) == 1:
                (named,) = last[value]
            else:
                continue
            found.append(ImageName(path, number + 1, match["name"], named))
    return found
