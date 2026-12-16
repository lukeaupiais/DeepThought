"""Classes of a scip-python index that satisfy a ``typing.Protocol`` of it
structurally, as pyright checks them, recorded in the index as the
``is_implementation`` relationships a nominal subclass gets.

A Protocol is satisfied by any class with matching members, without
naming the Protocol, so the indexer records nothing between them. For each
Protocol of the index (a class whose bases include ``typing.Protocol`` or
``typing_extensions.Protocol``) and each other class of the index defining
every method the Protocol declares, pyright is asked, in the environment
the index was made in, whether a value of the class may be returned where
the Protocol is expected. Two control questions run beside it: the class
must not be returnable as ``int`` and ``int`` not as the Protocol, so a
class or Protocol pyright could not resolve (an unknown type, assignable
everywhere) is never taken as satisfying it. A satisfied pair gets a
relationship from the class to the Protocol and from each of the class's
own methods to the Protocol method of its name. A class whose matching
method is inherited is left out: the inherited method is shared with other
subclasses, which need not satisfy the Protocol.

A class of an installed package the index references (a library client
the repository types with a Protocol of its own) is asked about each
Protocol too. It has no methods in the index to compare first, so pyright
alone decides; a satisfied pair is recorded on the class's external symbol
information, from the class to the Protocol."""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass, field

_PROTOCOL_BASES = ("typing/Protocol#", "typing_extensions/Protocol#")
_METHOD = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)\(\)\.")
_TYPE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)#")


@dataclass
class _Class:
    symbol: str
    module: str
    path: tuple
    info: object
    methods: dict = field(default_factory=dict)  # name -> SymbolInformation
    bases: set = field(default_factory=set)


def _descriptor(symbol):
    """(module, class path) of a scip-python class symbol whose descriptors
    are a module then types only (`pkg.mod`/Outer#Inner#), else None."""
    parts = symbol.split(" ", 4)
    if len(parts) != 5 or parts[0] == "local":
        return None
    descriptor = parts[4]
    if descriptor.startswith("`"):
        end = descriptor.find("`", 1)
        if end < 0:
            return None
        module, rest = descriptor[1:end], descriptor[end + 1 :]
    else:
        module, _, rest = descriptor.partition("/")
        rest = "/" + rest
    if not rest.startswith("/") or not module:
        return None
    rest = rest[1:]
    path, position = [], 0
    while position < len(rest):
        match = _TYPE.match(rest, position)
        if match is None:
            return None
        path.append(match.group(1))
        position = match.end()
    return (module, tuple(path)) if path else None


def _classes(index):
    """{symbol: _Class} of the classes the index's documents define, with
    their own methods and the symbols they record as bases."""
    found, methods = {}, []
    for document in index.documents:
        for info in document.symbols:
            symbol = info.symbol
            if symbol.endswith("#"):
                described = _descriptor(symbol)
                if described is not None:
                    found[symbol] = _Class(symbol, *described, info)
                    found[symbol].bases = {
                        r.symbol for r in info.relationships if r.is_implementation
                    }
            elif symbol.endswith(")."):
                owner, _, tail = symbol.rpartition("#")
                match = _METHOD.fullmatch(tail)
                if match is not None:
                    methods.append((owner + "#", match.group(1), info))
    for owner, name, info in methods:
        if owner in found:
            found[owner].methods.setdefault(name, info)
    return found


def _is_protocol(cls):
    return any(
        base.split(" ", 4)[-1] in _PROTOCOL_BASES and base.split(" ", 1)[0] != "local"
        for base in cls.bases
    )


def _members(protocol, classes, seen=None):
    """{name: SymbolInformation} of the methods ``protocol`` declares, its
    own and those of the Protocols of the index it extends."""
    seen = seen if seen is not None else set()
    seen.add(protocol.symbol)
    members = {}
    for base in sorted(protocol.bases):
        other = classes.get(base)
        if other is not None and other.symbol not in seen and _is_protocol(other):
            for name, info in _members(other, classes, seen).items():
                members.setdefault(name, info)
    members.update(protocol.methods)
    return members


def _referenced(index, classes):
    """_Class (no information, no methods) for each class symbol of
    another package the index's documents reference."""
    found = {}
    for document in index.documents:
        for occurrence in document.occurrences:
            symbol = occurrence.symbol
            if (
                symbol.endswith("#")
                and symbol not in classes
                and symbol not in found
                and not symbol.startswith("local ")
            ):
                described = _descriptor(symbol)
                if described is not None:
                    found[symbol] = _Class(symbol, *described, None)
    return [found[s] for s in sorted(found)]


def candidates(index):
    """(Protocol, class, {method name: (Protocol method info, class method
    info)}) for each Protocol of the index with methods and each class of
    the index, not a Protocol and not already naming it as a base, that
    defines every one of those methods itself; and (Protocol, class, {}) for
    each class of another package the index references."""
    classes = _classes(index)
    referenced = _referenced(index, classes)
    protocols = [c for c in classes.values() if _is_protocol(c)]
    pairs = []
    for protocol in sorted(protocols, key=lambda c: c.symbol):
        members = _members(protocol, classes)
        if not members:
            continue
        for cls in sorted(classes.values(), key=lambda c: c.symbol):
            if (
                cls is protocol
                or _is_protocol(cls)
                or protocol.symbol in cls.bases
                or not set(members) <= set(cls.methods)
            ):
                continue
            pairs.append(
                (
                    protocol,
                    cls,
                    {n: (members[n], cls.methods[n]) for n in sorted(members)},
                )
            )
        pairs.extend((protocol, cls, {}) for cls in referenced)
    return pairs


def check_source(pairs):
    """The Python source asking pyright about each pair, and {line: (pair
    index, question)}, the question one of "satisfies", "class known",
    "protocol known"."""
    modules = {}
    for protocol, cls, _ in pairs:
        for item in (protocol, cls):
            modules.setdefault(item.module, f"_m{len(modules)}")
    lines = [f"import {m} as {alias}" for m, alias in modules.items()]
    questions = {}
    for number, (protocol, cls, _) in enumerate(pairs):
        p = modules[protocol.module] + "." + ".".join(protocol.path)
        c = modules[cls.module] + "." + ".".join(cls.path)
        for question, annotation, result in (
            ("satisfies", c, p),
            ("class known", c, "int"),
            ("protocol known", "int", p),
        ):
            lines.append(
                f'def _q{number}_{len(questions)}(x: "{annotation}") -> "{result}":'
            )
            lines.append("    return x")
            questions[len(lines)] = (number, question)
    return "\n".join(lines) + "\n", questions


def satisfied(pairs, errors, questions):
    """Indexes of the pairs whose class pyright finds assignable to the
    Protocol, both types known (see the module docstring); ``errors`` is
    the set of 1-based lines pyright reports an error on."""
    answers = {}
    for line, (number, question) in questions.items():
        answers.setdefault(number, {})[question] = line in errors
    return {
        number
        for number, answer in answers.items()
        if answer.get("satisfies") is False
        and answer.get("class known") is True
        and answer.get("protocol known") is True
    }


def record(index, pairs, chosen):
    """Add the relationships of the chosen pairs to their SymbolInformation
    (see the module docstring); returns how many were added."""
    added = 0
    external = {info.symbol: info for info in index.external_symbols}
    for number in sorted(chosen):
        protocol, cls, methods = pairs[number]
        if cls.info is None:
            cls.info = external.get(cls.symbol)
            if cls.info is None:
                cls.info = external[cls.symbol] = index.external_symbols.add(
                    symbol=cls.symbol
                )
        targets = [(cls.info, protocol.symbol)] + [
            (method, member.symbol) for member, method in methods.values()
        ]
        for info, symbol in targets:
            if any(
                r.symbol == symbol and r.is_implementation for r in info.relationships
            ):
                continue
            relationship = info.relationships.add()
            relationship.symbol = symbol
            relationship.is_implementation = True
            added += 1
    return added


def _start_line(diagnostic):
    """The 1-based line a pyright diagnostic starts on; None when it has no
    range (an error of a whole file or of the configuration)."""
    start = (diagnostic.get("range") or {}).get("start") or {}
    line = start.get("line")
    return line + 1 if isinstance(line, int) else None


def link_protocols(index, command, cwd, env, scratch, timeout):
    """Check the index's Protocol candidates with pyright (``command``, run
    in ``cwd`` with ``env``, the environment the index was made in) and
    record the satisfied ones in ``index``. Returns the counts for the
    receipt, or None when the index has no candidate."""
    pairs = candidates(index)
    if not pairs:
        return None
    source, questions = check_source(pairs)
    path = scratch / "deepthought_protocols.py"
    path.write_text(source, "utf-8")
    try:
        completed = subprocess.run(
            [*command, "--outputjson", str(path)],
            cwd=cwd,
            env=env,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {"candidates": len(pairs), "status": "failed", "reason": "timeout"}
    try:
        report = json.loads(completed.stdout or b"{}")
    except ValueError:
        return {
            "candidates": len(pairs),
            "status": "failed",
            "reason": completed.stderr.decode(errors="replace").strip()[:300],
        }
    errors, unplaced = set(), []
    for item in report.get("generalDiagnostics", []):
        if item.get("severity") != "error" or not item.get("file", "").endswith(
            path.name
        ):
            continue
        line = _start_line(item)
        if line is None:
            unplaced.append(item.get("message", "").splitlines()[0:1])
        else:
            errors.add(line)
    if unplaced:
        # An error pyright gives the check file without a line (a file- or
        # configuration-level error) answers none of its questions, so no
        # answer can be trusted.
        return {
            "candidates": len(pairs),
            "status": "failed",
            "reason": "pyright error without a line: "
            + (unplaced[0][0] if unplaced[0] else "")[:300],
        }
    chosen = satisfied(pairs, errors, questions)
    return {
        "candidates": len(pairs),
        "status": "checked",
        "satisfied": len(chosen),
        "relationships": record(index, pairs, chosen),
    }
