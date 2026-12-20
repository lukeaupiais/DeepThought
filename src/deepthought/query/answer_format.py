"""One answer format for every graph and planning tool.

An agent reads a graph answer the way it reads grep or a file: a plain
opening sentence, then every place that matters, one line each, grouped by
component, in words rather than graph terms, then whether the answer is
complete, one next step and a list of places to copy.

A place line reads ``file:line Name: mechanism, outcome``: where it is, how
the subject touches it (``calls DurableTask``, ``implements
V1DispatcherServer``, ``uses package google.golang.org/grpc``) and, when the
caller knows it, what then happens there (``throws to caller``, ``falls back
to the database``). Generated code is listed apart, by file, to regenerate
rather than edit. Places that only pass the subject on are counted per
group, with the call that lists them, never dropped silently. Counts are in
places and files, never declarations or nodes; names are short (``Type.
Method``, a file path), never qualified names, relation types or ids, except
an id the agent passes back.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# How a relation from a place to the subject reads, and where it sorts in its
# group: shared resources first (a lock, a queue, a cache), then contracts
# served or called, then code links from the strongest to the weakest.
_WORDING = {
    "USES_DATASTORE": ("uses {t}", 10),
    "PUBLISHES": ("publishes to {t}", 12),
    "CONSUMES": ("consumes from {t}", 13),
    "HANDLES": ("serves {t}", 20),
    "REQUESTS": ("calls {t} over the network", 22),
    "IMPLEMENTS": ("implements {t}", 30),
    "INHERITS_FROM": ("extends {t}", 31),
    "DISPATCHES_TO": ("runs {t} through an interface", 32),
    "WRAPS": ("implements the same method as {t} and calls through to it", 33),
    "CALLS": ("calls {t}", 40),
    # A caller past a changed check's direct users that hands it, through
    # {t}, the record the check decides on.
    "PASSES_ON": ("hands the changed check what it decides on, through {t}", 41),
    "RUNS": ("runs {t}", 41),
    "REFERENCES_FUNCTION": ("passes {t} as a value", 42),
    "SIGNATURE_USES": ("takes or returns {t}", 50),
    "USES_TYPE": ("uses type {t}", 51),
    "WRITES_FIELD": ("writes {t}", 52),
    "READS_FIELD": ("reads {t}", 53),
    "WRITES_VALUE": ("assigns {t}", 52),
    "COPIES_FIELD": ("is copied into {t}", 52),
    "HOLDS_COPY": ("holds a copy of {t}", 52),
    # A constructor whose class uses a replaced target; ``via`` names the
    # replacement, which its other users take in their constructors.
    "INJECTS": (
        "its class uses {t}: inject the replacement here, as its users do",
        29,
    ),
    "READS_VALUE": ("reads {t}", 53),
    "WRITES": ("writes {t}", 54),
    "READS": ("reads {t}", 55),
    "WRITES_COLUMN": ("writes column {t}", 56),
    "READS_COLUMN": ("reads column {t}", 57),
    "REFERENCES_TABLE": ("names table {t}", 58),
    "CATCHES": ("handles error {t}", 60),
    "RAISES": ("raises {t}", 61),
    "USES_PACKAGE": ("uses package {t}", 70),
    "READS_CONFIG": ("reads setting {t}", 80),
    "READS_ENV": ("reads environment variable {t}", 81),
    "SETS_ENV": ("sets environment variable {t}", 82),
    "ADDRESSED_BY": ("is addressed by {t}", 83),
    "POSSIBLY_SHARED": ("may be the same table as {t}", 85),
    "CONNECTS_TO": ("connects to {t}", 84),
    "USES_FIXTURE": ("uses test fixture {t}", 90),
    "IMPORTS": ("imports {t}", 91),
    "IMPORTS_PACKAGE": ("imports package {t}", 92),
}
_HASH = re.compile(r"[0-9a-f]{64}")
_UNIT_KINDS = ("compose_service", "k8s_workload", "k8s_service")
_PACKAGE_KINDS = ("go-package", "npm-package", "python-package", "package")
# Lines listed per group before the rest becomes a count with its call.
PER_GROUP = 40


def short_name(qualified_name):
    """The name an agent would write for a qualified name: ``Type.Method``,
    a package, a route or a file, without the repository or a content hash."""
    if not qualified_name:
        return ""
    parts = [p for p in str(qualified_name).split("::") if p]
    if len(parts) > 1:
        parts = parts[1:]  # the repository
    parts = [p for p in parts if not _HASH.fullmatch(p)]
    if not parts:
        return ""
    if parts[0] in _PACKAGE_KINDS and len(parts) > 1:
        return parts[1]
    if parts[-1] == "file" and len(parts) > 1:
        return parts[-2]
    if parts[-1] == "component" and len(parts) > 2:
        # manifest::kind::name::component (a deployment unit) or
        # manifest::kind::component (a package: its directory).
        if len(parts) > 3 and parts[-3] in _UNIT_KINDS:
            return parts[-2]
        directory = parts[-3].rsplit("/", 1)[0] if "/" in parts[-3] else ""
        return directory.rsplit("/", 1)[-1] or parts[-3]
    if "column" in parts[:-1] and "db-table" in parts:
        table = parts[parts.index("db-table") + 1]
        return f"{table}.{parts[-1]}"
    if len(parts) > 1 and parts[-2] in ("db-table", "grpc", "datastore", "error-code"):
        return parts[-1]
    if parts[-1] in ("http-route", "graphql-field", "file") and len(parts) > 1:
        return parts[-2]
    return parts[-1]


def mechanism(relations, targets=(), via=None):
    """How a place is touched, in words, and its sort rank: the strongest
    relation names the first changed target (``calls helper``)."""
    target = ", ".join(sorted({short_name(t) for t in targets if t})[:2]) or "it"
    known = sorted(
        (
            _WORDING.get(r, (r.lower().replace("_", " ") + " {t}", 99))
            for r in relations
        ),
        key=lambda pair: pair[1],
    )
    if not known:
        return f"depends on {target}", 99
    text, rank = known[0]
    words = text.format(t=target)
    if via:
        words += f" (through {via})"
    return words, rank


@dataclass
class Place:
    """One place in an answer."""

    file: str | None
    line: int | None
    name: str
    mechanism: str
    rank: int = 99
    outcome: str | None = None
    component: str | None = None
    generated: bool = False
    test: bool = False
    passes_on: bool = False
    extra: dict = field(default_factory=dict)

    @property
    def where(self):
        if not self.file:
            return self.name
        return f"{self.file}:{self.line}" if self.line else self.file

    def line_text(self):
        text = f"{self.where} {self.name}: {self.mechanism}"
        if self.name == self.file:
            text = f"{self.where}: {self.mechanism}"
        return text + (f", {self.outcome}" if self.outcome else "")


def counted(places, *, unit="place"):
    """``458 places in 97 files across 6 components``."""
    places = list(places)
    files = {p.file for p in places if p.file}
    groups = {p.component for p in places if p.component}
    text = _plural(len(places), unit)
    if files:
        text += f" in {_plural(len(files), 'file')}"
    if len(groups) > 1:
        text += f" across {_plural(len(groups), 'component')}"
    return text


def _plural(n, word):
    return f"{n} {word}" if n == 1 else f"{n:,} {word}s"


def groups(places, per_group=PER_GROUP):
    """Hand-written places by group name, as ``grouped`` names the groups."""
    by_group = {}
    for place in places:
        if not place.generated and not place.test:
            by_group.setdefault(place.component or "./", []).append(place)
    return _split(by_group, per_group)


def grouped(places, *, ask, per_group=PER_GROUP, group=None):
    """Hand-written places by component, largest group first, one line each,
    ordered by mechanism then file and line; tests and generated code by
    file apart.

    ``ask(group_id)`` is the call that lists a whole group (``getPlan(...,
    group="server")``). ``group`` keeps only that group, every line of it.
    """
    places = list(places)
    made = [p for p in places if p.generated]
    tests = [p for p in places if p.test and not p.generated]
    by_group = groups(places, per_group)
    if group is not None:
        by_group = pick_group(by_group, group)
    out = []
    for name, members in sorted(by_group.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        members.sort(key=lambda p: (p.rank, p.file or "", p.line or 0, p.name))
        changing = [p for p in members if not p.passes_on]
        passing = [p for p in members if p.passes_on]
        limit = None if group is not None else per_group
        shown = changing if limit is None else changing[:limit]
        entry = {
            "component": name,
            "says": counted(members),
            "places": [p.line_text() for p in shown],
        }
        if len(shown) < len(changing):
            entry["more"] = f"{len(changing) - len(shown)} more in {name}: {ask(name)}"
        if passing:
            if group is not None:
                entry["only_pass_it_on"] = [p.line_text() for p in passing]
            else:
                entry["only_pass_it_on"] = (
                    f"{_plural(len(passing), 'place')} in {name} only pass it on: "
                    f"{ask(name)}"
                )
        out.append(entry)
    answer = {"by_component": out}
    if tests and group is None:
        answer["tests"] = {
            "says": f"{counted(tests)} are in tests: update them with the change",
            "files": sorted({p.file for p in tests if p.file}),
        }
    if made and group is None:
        files = sorted({p.file for p in made if p.file})
        answer["generated"] = {
            "says": f"{counted(made)} are generated code: regenerate these files, "
            "don't edit them",
            "files": files,
        }
    return answer


def pick_group(by_group, group):
    """The groups ``group`` names: the group itself; every part of a
    component split by directory (``component › dir``) when it names the
    component; else, when it names a directory (with or without its
    trailing slash), the places under it, in their groups."""
    if group in by_group:
        return {group: by_group[group]}
    want = str(group).strip()
    if " › " in want:
        # A part named as an answer split it, from an answer split finer.
        component, _, want = want.partition(" › ")
        by_group = {
            k: v for k, v in by_group.items() if k.partition(" › ")[0] == component
        }
    want = want.rstrip("/")
    parts = {k: v for k, v in by_group.items() if k.partition(" › ")[0] == want}
    if parts:
        return parts
    under = {}
    for key, members in by_group.items():
        inside = [p for p in members if (p.file or "").startswith(want + "/")]
        if inside:
            under[key] = inside
    return under


def _split(by_group, per_group):
    """A component too big to read as one group (a Go module that is the
    whole repository) splits by directory: ``component › dir``."""
    out = {}
    for name, members in by_group.items():
        dirs = {_directory(p.file) for p in members}
        if len(members) <= per_group or len(dirs) < 2:
            out[name] = members
            continue
        for place in members:
            out.setdefault(f"{name} › {_directory(place.file)}", []).append(place)
    return out


def _directory(path, depth=3):
    parts = (path or "").split("/")[:-1][:depth]
    return "/".join(parts) + "/" if parts else "./"


def copy_list(places):
    """Each hand-written place as ``file:line``, once, in file order."""
    seen, out = set(), []
    for place in sorted(
        (p for p in places if not p.generated and p.file),
        key=lambda p: (p.file, p.line or 0),
    ):
        if place.where not in seen:
            seen.add(place.where)
            out.append(place.where)
    return out


def paste(places, *, total=None, rest=None):
    """The listed places as one block to paste into an answer: a header that
    says how many there are, and asks for every line, then ``file:line
    Name`` per place, once, in file order. An agent that rewrites a long list
    into themes (``methods such as ...``) drops places; one it can paste
    keeps them. ``total`` is how many places there are in all when fewer
    are listed, ``rest`` the call that lists the others."""
    seen, lines = set(), []
    for place in sorted(
        (p for p in places if not p.generated and not p.test and p.file),
        key=lambda p: (p.file, p.line or 0, p.name),
    ):
        text = (
            place.where if place.name == place.file else f"{place.where} {place.name}"
        )
        if text not in seen:
            seen.add(text)
            lines.append(text)
    if total is not None and total > len(lines):
        head = (
            f"Listed {len(lines):,} of {_plural(total, 'place')}. Paste every "
            "line into your answer, one place per line"
            + (f", then list the rest: {rest}." if rest else ".")
        )
    else:
        head = (
            f"{_plural(len(lines), 'place')}. Paste every line into your "
            "answer, one place per line: each is a separate place to check "
            "or change."
        )
    return "\n".join([head, *lines])


def _nested(texts):
    """``texts`` (``Name (line)`` items of one file, in line order) with a
    member listed after its declaration written inside it: ``Client (24)
    {Send (31), Close (40)}`` for ``Client.Send (31)`` and ``Client.Close
    (40)``. Every name is kept; only the repeated owner prefix goes. A
    tagged member stays as it is."""
    out, inside, tops = [], {}, {}
    for text in texts:
        bare = re.split(r" [(\[]", text, maxsplit=1)[0]
        owner = bare.rsplit(".", 1)[0] if "." in bare else None
        # A member that carries its own tag ([must change: ...]) keeps its
        # full name: its reason reads on its own.
        if owner is not None and owner in tops and "[" not in text:
            inside[tops[owner]].append(text[len(owner) + 1 :])
            continue
        tops.setdefault(bare, len(out))
        inside[len(out)] = []
        out.append(text)
    return [
        t + (" {" + ", ".join(inside[i]) + "}" if inside[i] else "")
        for i, t in enumerate(out)
    ]


def paste_by_file(places, *, limit=60000, order=None, effects=None, rest=None, keep=40):
    """Every place as one block to paste, one line per file: ``file: Name
    (line), Other (line)``. Nothing is folded into a count, so an agent
    that pastes it reports every place; one line per file keeps a long
    answer short. ``order`` lists files most consequential first (the rest
    follow by path), ``effects`` maps a file to what happens there, said at
    the end of its line. Past ``limit`` characters each file keeps its
    first names and says how many more it has, then the later files are
    their paths and counts, but the first ``keep`` files keep their names
    and effects: the farthest files become a count before they lose them."""
    by_file = {}
    for place in sorted(
        (p for p in places if not p.generated and not p.test and p.file),
        key=lambda p: (p.file, p.line or 0, p.name),
    ):
        name = "" if place.name == place.file else place.name
        text = f"{name} ({place.line})" if name and place.line else name
        names = by_file.setdefault(place.file, [])
        if text and text not in names:
            names.append(text)
    total = sum(max(len(v), 1) for v in by_file.values())
    rank = {file: i for i, file in enumerate(order or ())}
    files = sorted(by_file, key=lambda f: (rank.get(f, len(rank)), f))
    effects = effects or {}

    def render(cap, full=None):
        # Past ``full`` files a line is the file alone, with its count.
        lines = []
        for i, file in enumerate(files):
            names = by_file[file]
            if full is not None and i >= full:
                lines.append(file + (f" ({len(names)})" if len(names) > 1 else ""))
                continue
            shown = names if cap is None else names[:cap]
            text = file + (": " + ", ".join(_nested(shown)) if shown else "")
            if len(shown) < len(names):
                text += f" and {len(names) - len(shown)} more"
            if effects.get(file):
                text += f"; {effects[file]}"
            lines.append(text)
        return lines

    def size(lines):
        return sum(len(x) + 1 for x in lines)

    lines, cap, full = render(None), None, None
    while size(lines) > limit and cap != 3:
        cap = max(3, (cap or max(len(v) for v in by_file.values())) // 2)
        lines = render(cap)
    if size(lines) > limit:
        # Even three names a file is too long: the most consequential files
        # keep theirs, the rest are their paths and counts.
        floor = min(keep, len(files))
        full = len(files)
        while size(lines) > limit and full > floor:
            full = max(floor, full - max(1, full // 4))
            lines = render(cap, full)
    left = 0
    while size(lines) > limit and len(lines) > 1:
        # Paths alone are too long: the farthest files become a count.
        cut = max(1, len(lines) // 8)
        lines, left = lines[:-cut], left + cut
    if left:
        lines.append(
            f"and {_plural(left, 'more file')} farther from the change"
            + (f": {rest}" if rest else "")
        )
    head = (
        f"{_plural(total, 'place')} in {_plural(len(by_file), 'file')}"
        + (", most consequential first" if order else "")
        + ". Paste every line into your answer: each is one file and the "
        "places in it to check or change"
        + (", with how many more a file has past the first few" if cap else "")
        + (
            "; names in {braces} are members of the name before them"
            if any("{" in line for line in lines)
            else ""
        )
        + (
            f"; past the first {full:,} files, each is its path and its count"
            if full is not None and full < len(files) - left
            else ""
        )
        + "."
    )
    return "\n".join([head, *lines])


def completeness(*, unlinked=None, ambiguous=0, blind=(), covered_by_graph=True):
    """Whether the places listed are all there are, in words."""
    unlinked = {k: v for k, v in (unlinked or {}).items() if v}
    gaps = []
    if unlinked:
        names = ", ".join(sorted(unlinked)[:4])
        total = sum(unlinked.values())
        gaps.append(
            f"{_plural(total, 'call')} named {names} could not be linked to a "
            f"declaration: grep for them"
        )
    if ambiguous:
        gaps.append(
            f"{_plural(ambiguous, 'call')} could be this or another declaration "
            "of the same name: check them"
        )
    gaps.extend(blind)
    if not gaps and covered_by_graph:
        return "Complete: every use the compilers and indexers saw is listed."
    return "Not complete: " + "; ".join(gaps) + "."


def _names(pick, target):
    """Whether a did-you-mean pick (``name (kind)`` or ``file:line (name,
    kind)``) carries exactly ``target`` as its name."""
    inner = pick.split(" (", 1)
    name = inner[1].split(",")[0].rstrip(")") if ":" in inner[0] and len(inner) > 1 else inner[0]
    return name == target or name.endswith("." + target)


def did_you_mean(target, candidates, *, limit=5):
    """An unknown target's answer: what it could have meant, as targets to
    copy."""
    picks = list(dict.fromkeys(c for c in candidates if c))[:limit]
    if not picks:
        return {
            "says": f"Nothing named {target} is in this snapshot.",
            "next": "Name a declaration (Type.method), a file path, file:line, "
            "a package or a contract (an HTTP route or a gRPC method).",
        }
    shared = sum(_names(p, target) for p in picks)
    return {
        "says": (
            f"{target} names {shared} declarations; pick one."
            if shared > 1
            else f"Nothing is named exactly {target}."
        ),
        "did_you_mean": picks,
        "next": (
            "Retry with one of these targets (the words in brackets say what "
            f"it is and may be left out), e.g. {picks[0].split(' (')[0]!r}."
        ),
    }
