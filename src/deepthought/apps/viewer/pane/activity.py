"""What an agent's own step is, from the event its app reports.

The apps the plugin runs in tell it about each step of the agent (a prompt, a
search, a file read, an edit, a command) before and after it happens. Tools
differ between apps and new ones appear, so a step is read from the shape of
its input, not from the tool's name: a patch or a replacement text is an edit,
a pattern a search, a path a read, a command whatever its program does.

A place is anything in the input or the reply that is a file or a folder of
the workspace. Only names are kept, never a file's text or a command's output.
"""

import re
import shlex
import subprocess
from functools import lru_cache
from pathlib import Path

FILES_KEPT = 200
NAMES_KEPT = 1000
WORDS = 60
_PATCH_FILE = re.compile(
    r"^\*\*\* (?:(?:Add|Update|Delete) File|Move to): (.+?)\s*$", re.M
)
# What may be a path in a reply: up to a space, a quote or a colon.
_WORD = re.compile(r"[^\s:'\"`<>|(),;=]*[^\s:'\"`<>|(),;=.]")
_REPLY_READ = 200_000
_EDIT_TEXT = ("old_string", "new_string", "new_source", "content", "edits")
_PATTERN = ("pattern", "regex", "query")
_PATH = ("file_path", "notebook_path", "path", "paths", "file", "files", "directory")

# Programs that look for something or list files, and ones that show a file.
_SEARCHES = frozenset("rg grep egrep fgrep ag ack find fd fdfind ls tree".split())
_READS = frozenset("cat bat head tail less more nl sed awk wc jq diff".split())
_SHELLS = frozenset("sh bash zsh dash fish".split())
# Programs that write the file they read when told to.
_IN_PLACE = frozenset(("sed", "perl"))
_BREAKS = frozenset(("|", "||", "&&", ";", "&", "\n"))
# The first argument of these says where to look for, not where to look.
_PATTERN_FIRST = frozenset("rg grep egrep fgrep ag ack".split())


@lru_cache(maxsize=4096)
def _checkout(folder):
    """The Git checkout a folder is in, or None."""
    here = Path(folder)
    for one in (here, *here.parents):
        if (one / ".git").exists():
            return one
    return None


def _relative(path, workspace):
    """``path`` as the graph names it. The same project checked out in another
    folder (a worktree the app made for this chat) has the same names."""
    top = _checkout(str(path if path.is_dir() else path.parent))
    inside = path.is_relative_to(workspace)
    if inside and (top is None or top == _checkout(str(workspace))):
        return path.relative_to(workspace).as_posix()
    if top is not None and _same_project(top, workspace):
        return path.relative_to(top).as_posix()
    return None


@lru_cache(maxsize=256)
def _project(top):
    """The Git folder all worktrees of one checkout share."""
    held = Path(top) / ".git"
    if held.is_dir():
        return held.resolve()
    try:
        words = held.read_text().strip()
    except OSError:
        return None
    own = (Path(top) / words.removeprefix("gitdir:").strip()).resolve()
    return own.parent.parent if own.parent.name == "worktrees" else own


def _same_project(top, workspace):
    home = _checkout(str(workspace))
    return home is not None and _project(str(top)) == _project(str(home))


def place(text, cwd, workspace, *, there=True):
    """``(path, whether it is a folder)`` when ``text`` names a file or a
    folder of the workspace, else None. With ``there`` false, a file that
    does not exist (yet, or any more) counts too."""
    if not text or len(text) > 400 or "\0" in text or text.startswith("-"):
        return None
    try:
        path = (Path(cwd or workspace) / Path(text)).resolve()
        if there and not path.exists():
            return None
        name = _relative(path, Path(workspace))
        return None if name is None else (name, path.is_dir())
    except (OSError, ValueError, RuntimeError):
        return None


def _commands(text):
    """A command line as the simple commands it runs, each a list of words."""
    try:
        lexer = shlex.shlex(text, posix=True, punctuation_chars=";|&<>\n")
        lexer.whitespace = " \t\r"
        lexer.whitespace_split = True
        lexer.commenters = ""
        words = list(lexer)
    except ValueError:  # Quotes that do not close.
        words = text.split()
    out, now = [], []
    for word in words:
        if word in _BREAKS or not word.strip(";|&\n"):
            out.append(now)
            now = []
        else:
            now.append(word)
    out.append(now)
    simple = []
    for command in out:
        while command and re.fullmatch(r"\w+=.*", command[0], re.S):
            command = command[1:]
        if not command:
            continue
        program = command[0].rsplit("/", 1)[-1]
        inner = [w for w in command[1:] if not w.startswith("-")]
        if program in _SHELLS and len(command) > 2 and "c" in command[1] and inner:
            simple += _commands(inner[0])
        else:
            simple.append([program, *command[1:]])
    return simple


def _redirected(words):
    """The words of a command without its redirections, and the file it
    writes its output to, if any."""
    kept, target, i = [], None, 0
    while i < len(words):
        if words[i].strip("<>&"):
            kept.append(words[i])
            i += 1
            continue
        into = words[i + 1] if i + 1 < len(words) else ""
        if words[i] in (">", ">>") and into and not into.startswith("/dev/"):
            target = into
        i += 2
    return kept, target


def _clip(text, most=WORDS):
    text = " ".join(text.split())
    return text if len(text) <= most else text[: most - 1].rstrip() + "…"


def _named(paths):
    names = [p.rstrip("/").rsplit("/", 1)[-1] for p in paths]
    return names[0] + (f" +{len(names) - 1}" if len(names) > 1 else "")


def edit_title(files):
    return f"Edits {_named(files)}"


def _strings(value):
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple)):
        return [s for v in value for s in _strings(v)]
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v)]
    return []


class _Step:
    def __init__(self, cwd, workspace):
        self.cwd, self.workspace = cwd, workspace
        self.files, self.folders = {}, {}

    def add(self, texts, *, there=True):
        found = []
        for text in texts:
            held = place(text, self.cwd, self.workspace, there=there)
            if held:
                (self.folders if held[1] else self.files)[held[0]] = True
                found.append(held[0])
        return found


def _command(step, text):
    """The title and kind of a command line."""
    kinds, title = [], None
    for command in _commands(text):
        program, (words, target) = command[0], _redirected(command[1:])
        if program == "cd":
            held = [w for w in words if not w.startswith("-")]
            if held:
                step.cwd = str(Path(step.cwd or step.workspace) / held[0])
            continue
        plain = [w for w in words if not w.startswith("-")]
        if program == "git" and plain[:1] == ["grep"]:
            program, plain = "grep", plain[1:]
        kind = (
            "search" if program in _SEARCHES else "read" if program in _READS else "run"
        )
        # The first word of a search by text is the text, not a place.
        found = step.add(plain[1:] if program in _PATTERN_FIRST else plain)
        if program in _IN_PLACE and found and any(w.startswith("-i") for w in words):
            kind = "edit"
        elif target:
            kind = "run"
        said = None
        if kind == "edit":
            said = edit_title(found)
        elif kind == "search" and program in _PATTERN_FIRST and plain:
            said = f"Searches {_clip(plain[0], 32)}"
        elif kind == "search":
            said = f"Looks in {_named(found)}" if found else "Looks through the files"
        elif kind == "read" and found:
            said = f"Reads {_named(found)}"
        elif target:
            said = f"Writes {_named([target])}"
        elif kind == "run":
            said = f"Runs {_clip(' '.join([program, *plain[:2]]), 40)}"
        kinds.append(kind)
        # What it runs says more than what it looked at on the way.
        doing = kind in ("run", "edit")
        if said and (title is None or (doing and not {"run", "edit"} & {*kinds[:-1]})):
            title = said
    if "run" in kinds or "edit" in kinds:
        kind = "run" if "run" in kinds else "edit"
    else:
        kind = kinds[0] if kinds else "run"
    return title or "Runs a command", kind


def _listed(value):
    """The agent's own list of things to do, when that is what ``value`` is."""
    for held in value.values():
        if (
            isinstance(held, list)
            and held
            and all(
                isinstance(i, dict) and isinstance(i.get("status"), str) for i in held
            )
        ):
            return held
    return None


def _names(value):
    """The names an edit writes or takes out: of a patch, only those on its
    changed lines."""
    texts = [s for n in _EDIT_TEXT for s in _strings(value.get(n))]
    for text in _strings(value):
        if _PATCH_FILE.search(text):
            texts += [w[1:] for w in text.splitlines() if w[:1] in ("+", "-")]
    return _words("\n".join(texts))


def _words(text):
    return dict.fromkeys(re.findall(r"[^\W\d]\w*", text))


def describe(value, cwd, workspace):
    """One step as ``{title, kind, files, folders, names}``. ``kind`` is ``edit``,
    ``search``, ``read``, ``run``, ``plan`` or ``other``. None for a step that
    has nothing to say: no place, no text, only its tool's name."""
    value = value if isinstance(value, dict) else {"command": value}
    step = _Step(cwd, workspace)
    command = value.get("command", value.get("cmd"))
    if isinstance(command, list):
        command = shlex.join(str(w) for w in command)
    command = command if isinstance(command, str) else ""
    texts = [command, *(v for v in value.values() if isinstance(v, str))]
    patched = list(dict.fromkeys(f for t in texts for f in _PATCH_FILE.findall(t)))
    given = [s for name in _PATH for s in _strings(value.get(name))]
    listed = _listed(value)
    said = value.get("description") or value.get("title")
    said = _clip(said) if isinstance(said, str) else ""
    if patched:
        step.add(patched, there=False)
        title, kind = edit_title(patched), "edit"
    elif command:
        title, kind = _command(step, command)
        if kind == "run":  # The agent's own words say what it is for.
            title = said or title
    elif given and any(name in value for name in _EDIT_TEXT):
        step.add(given, there=False)
        title, kind = edit_title(given), "edit"
    elif any(isinstance(value.get(n), str) for n in _PATTERN):
        step.add(given)
        wanted = next(value[n] for n in _PATTERN if isinstance(value.get(n), str))
        title, kind = f"Searches {_clip(wanted, 32)}", "search"
    elif listed:
        now = next((i for i in listed if i["status"] == "in_progress"), listed[0])
        doing = next(
            (now[k] for k in ("activeForm", "content", "step") if now.get(k)), ""
        )
        title, kind = _clip(str(doing)) or "Plans its work", "plan"
    elif given:
        step.add(given)
        title, kind = f"Reads {_named(given)}", "read"
    elif said:
        title, kind = said, "other"
    else:
        return None
    names = _names(value) if kind == "edit" else _words(command)
    return {
        "title": title,
        "names": list(names)[:NAMES_KEPT],
        "kind": kind,
        "files": list(step.files)[:FILES_KEPT],
        "folders": [f for f in step.folders if f != "."][:FILES_KEPT],
    }


def reached(kind, reply, cwd, workspace):
    """The files a search or a command came back with."""
    if kind not in ("search", "run"):
        return []
    text = "\n".join(_strings(reply))[:_REPLY_READ]
    found = {}
    for word in dict.fromkeys(_WORD.findall(text)):
        if "/" not in word and "." not in word:
            continue
        held = place(word, cwd, workspace)
        if held and not held[1]:
            found[held[0]] = True
            if len(found) >= FILES_KEPT:
                break
    return list(found)


def written(cwd, workspace, since):
    """The files of the workspace written after ``since`` (seconds since the
    epoch) that Git sees as changed or new: what a command changed, whatever
    program it ran. A file Git ignores or that is not text does not count."""
    top = _checkout(str(cwd or workspace)) or _checkout(str(workspace))
    if top is None:
        return []
    try:
        listed = subprocess.run(
            ["git", "ls-files", "-z", "-m", "-o", "--exclude-standard"],
            cwd=top,
            capture_output=True,
            timeout=5,
            check=True,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    found = {}
    for raw in listed.split(b"\0"):
        path = top / raw.decode("utf-8", "surrogateescape")
        try:
            if not raw or not path.is_file() or path.stat().st_mtime < since:
                continue
            with path.open("rb") as text:
                if b"\0" in text.read(8192):
                    continue
        except OSError:
            continue
        name = _relative(path, Path(workspace))
        if name is not None:
            found[name] = True
            if len(found) >= FILES_KEPT:
                break
    return list(found)
