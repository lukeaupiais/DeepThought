"""Architecture rules: the links the code must not have, checked on the
graph, on plans and between snapshots.

A rule names two sets of graph nodes and forbids links from the first to
the second: "code under web/ must not read or write any table", "the
billing component must not call the ledger component's code", "nothing
outside the store package writes the events table". A set is a
**selector**, any of (all must hold; a list means any of its values):

- ``path``: globs on the node's file (``web/**``, ``**/handlers/*.go``);
- ``component``: components the graph knows (a package, module or
  deployed service: by name or root directory);
- ``label``: node labels (``DbTable``, ``HttpRoute``, ``MessageDestination``,
  ``Function``);
- ``name``: globs on the node's name.

``via`` lists the link types the rule forbids (``CALLS``, ``READS``,
``WRITES``, ``REQUESTS``, ``PUBLISHES``, ...); by default every link that is
not containment (``CONTAINS``, ``DEFINES``, ``DECLARES``, ``PART_OF``,
``HAS_FIELD``, ``HAS_COLUMN``, ``GENERATED_FROM``). ``hops`` (0 to 4) lets
the source reach the forbidden link through that many calls, so "web must
not reach a table" holds through helpers. ``except`` is a selector of
sources the rule does not apply to.

The rules are the person's: they name their own paths, components and
labels. Nothing here knows a language, framework or codebase; a rule is
evaluated over whatever links the graph holds.

Rules are kept in the graph per repository (``ArchitectureRule``) and every
check of a snapshot is recorded (``ArchitectureCheck``), so drift is the
difference between two checks: violations a newer snapshot added and ones
it removed. A plan is checked against the same rules through the links it
proposes (the overlay's added links, and the links code it moves keeps
from its new place).
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone

SELECTOR_KEYS = ("path", "component", "label", "name")
RULE_KEYS = ("id", "description", "from", "to", "via", "hops", "except")
CONTAINMENT = (
    "CONTAINS",
    "DEFINES",
    "DECLARES",
    "PART_OF",
    "HAS_FIELD",
    "HAS_COLUMN",
    "GENERATED_FROM",
)
MAX_HOPS = 4
_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ------------------------------------------------------------ the rules


def glob_regex(pattern):
    """A path glob as a regular expression both Python and Neo4j read the
    same way: ``**`` any directories, ``*`` any text without ``/``, ``?``
    one character."""
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return "".join(out)


def _values(value, key):
    if isinstance(value, str):
        value = [value]
    if (
        not isinstance(value, list)
        or not value
        or not all(isinstance(v, str) and v.strip() for v in value)
    ):
        raise ValueError(f"{key} is text or a list of text")
    return [v.strip() for v in value]


def _selector(value, where):
    if not isinstance(value, dict) or not value:
        raise ValueError(f"{where} is a selector: {', '.join(SELECTOR_KEYS)}")
    unknown = sorted(set(value) - set(SELECTOR_KEYS))
    if unknown:
        raise ValueError(f"{where} has unknown keys {unknown}")
    out = {k: _values(v, f"{where}.{k}") for k, v in value.items()}
    for label in out.get("label", ()):
        if not _IDENTIFIER.match(label):
            raise ValueError(f"{where}.label {label!r} is not a label")
    return out


def parse_rules(text_or_data):
    """The rules of a YAML or JSON document (``{rules: [...]}`` or a list),
    checked."""
    data = text_or_data
    if isinstance(text_or_data, str):
        import yaml

        data = yaml.safe_load(text_or_data)
    if isinstance(data, dict):
        data = data.get("rules")
    if not isinstance(data, list) or not data:
        raise ValueError("the rules are a nonempty list under rules:")
    rules, seen = [], set()
    for n, raw in enumerate(data, 1):
        if not isinstance(raw, dict):
            raise ValueError(f"rule {n} is not a mapping")
        unknown = sorted(set(raw) - set(RULE_KEYS))
        if unknown:
            raise ValueError(f"rule {n} has unknown keys {unknown}")
        ident = str(raw.get("id") or f"r{n}")
        if ident in seen:
            raise ValueError(f"rule ids are unique: {ident}")
        seen.add(ident)
        rule = {
            "id": ident,
            "description": str(raw.get("description") or ""),
            "from": _selector(raw.get("from"), f"{ident}.from"),
            "to": _selector(raw.get("to"), f"{ident}.to"),
        }
        if raw.get("via") is not None:
            rule["via"] = _values(raw["via"], f"{ident}.via")
            for kind in rule["via"]:
                if not _IDENTIFIER.match(kind):
                    raise ValueError(f"{ident}.via {kind!r} is not a link type")
        hops = raw.get("hops", 0)
        if type(hops) is not int or not 0 <= hops <= MAX_HOPS:
            raise ValueError(f"{ident}.hops is a whole number from 0 to {MAX_HOPS}")
        rule["hops"] = hops
        if raw.get("except") is not None:
            rule["except"] = _selector(raw["except"], f"{ident}.except")
        rules.append(rule)
    return rules


def describe(rule):
    if rule["description"]:
        return rule["description"]

    def side(selector):
        return " and ".join(f"{k} {'|'.join(v)}" for k, v in selector.items())

    via = "|".join(rule.get("via") or ["link to"])
    reach = f" (through up to {rule['hops']} call(s))" if rule.get("hops") else ""
    return f"{side(rule['from'])} must not {via} {side(rule['to'])}{reach}"


# ------------------------------------------------------- Cypher selectors


def _cypher(selector, node, prefix):
    """A WHERE clause for ``node`` matching ``selector`` and its
    parameters."""
    parts, params = [], {}
    if "path" in selector:
        params[f"{prefix}_path"] = "|".join(
            f"(?:{glob_regex(p)})" for p in selector["path"]
        )
        parts.append(f"coalesce({node}.file_path, {node}.path, '') =~ ${prefix}_path")
    if "name" in selector:
        params[f"{prefix}_name"] = "|".join(
            f"(?:{glob_regex(p)})" for p in selector["name"]
        )
        parts.append(
            f"(coalesce({node}.name, '') =~ ${prefix}_name OR "
            f"coalesce({node}.display_name, '') =~ ${prefix}_name)"
        )
    if "label" in selector:
        params[f"{prefix}_labels"] = selector["label"]
        parts.append(f"any(l IN labels({node}) WHERE l IN ${prefix}_labels)")
    if "component" in selector:
        params[f"{prefix}_components"] = selector["component"]
        parts.append(
            f"(({node}:Component AND ({node}.name IN ${prefix}_components OR "
            f"{node}.root IN ${prefix}_components)) OR EXISTS {{ "
            f"MATCH (pf:File {{repo_url: $repo_url, snapshot_id: $snapshot_id}})"
            f"-[:PART_OF]->(pc:Component) "
            f"WHERE pf.path = coalesce({node}.file_path, {node}.path) "
            f"AND (pc.name IN ${prefix}_components OR pc.root IN "
            f"${prefix}_components) }})"
        )
    return " AND ".join(parts) or "true", params


def _query(rule):
    source, params = _cypher(rule["from"], "a", "f")
    target, more = _cypher(rule["to"], "b", "t")
    params.update(more)
    excluded = "true"
    if rule.get("except"):
        clause, more = _cypher(rule["except"], "a", "x")
        params.update(more)
        excluded = f"NOT ({clause})"
    if rule.get("via"):
        link = "type(r) IN $via"
        params["via"] = rule["via"]
    else:
        link = "NOT type(r) IN $containment"
        params["containment"] = list(CONTAINMENT)
    walk = (
        "MATCH (a)-[:CALLS*0..%d]->(m:GraphNode {repo_url: $repo_url, "
        "snapshot_id: $snapshot_id})-[r]->(b) " % rule["hops"]
        if rule["hops"]
        else "WITH a, a AS m MATCH (m)-[r]->(b) "
    )
    query = (
        "MATCH (a:GraphNode {repo_url: $repo_url, snapshot_id: $snapshot_id}) "
        f"WHERE {source} AND {excluded} "
        + walk
        + f"WHERE {link} AND b.repo_url = $repo_url "
        "AND (b.snapshot_id = $snapshot_id OR b.snapshot_id IS NULL) "
        f"AND {target} AND a <> b "
        "RETURN DISTINCT a.qualified_name AS from_qn, a.name AS from_name, "
        "coalesce(a.file_path, a.path) AS from_file, a.start_line AS from_line, "
        "type(r) AS link, coalesce(r.line, m.start_line) AS link_line, "
        "coalesce(m.file_path, m.path) AS link_file, "
        "CASE WHEN m = a THEN null ELSE m.name END AS through, "
        "coalesce(b.qualified_name, b.path, b.name) AS to_qn, "
        "coalesce(b.display_name, b.name, b.path) AS to_name, "
        "coalesce(b.file_path, b.path) AS to_file "
        "ORDER BY from_file, from_line, link, to_name"
    )
    return query, params


async def _read(service, query, **params):
    async with service.driver.session(
        database=service.database, default_access_mode="READ"
    ) as session:
        result = await session.run(query, params)
        return await result.data()


async def _write(service, query, **params):
    async with service.driver.session(
        database=service.database, default_access_mode="WRITE"
    ) as session:
        result = await session.run(query, params)
        return await result.data()


def _key(rule_id, v):
    return f"{rule_id}|{v['from_qn'] or v['from_file']}|{v['link']}|{v['to_qn']}"


async def violations(service, repo_url, snapshot_id, rules):
    """``[{rule, from_*, link, to_*, key}]`` on the snapshot."""
    out = []
    for rule in rules:
        query, params = _query(rule)
        for row in await _read(
            service, query, repo_url=repo_url, snapshot_id=snapshot_id, **params
        ):
            out.append({"rule": rule["id"], **row, "key": _key(rule["id"], row)})
    return out


# ------------------------------------------------------- kept in the graph

_CLEAR_RULES = """
MATCH (old:ArchitectureRule {rules_repo: $repo})
DETACH DELETE old
"""
_SET_RULES = """
UNWIND $rules AS r
CREATE (:ArchitectureRule {rules_repo: $repo, rule_id: r.id,
        description: r.description, rule: r.json, set_at: $at, set_by: $by})
"""
_GET_RULES = """
MATCH (r:ArchitectureRule {rules_repo: $repo})
RETURN r.rule AS rule ORDER BY r.rule_id
"""
_RECORD = """
MERGE (c:ArchitectureCheck {rules_repo: $repo, checked_snapshot: $snapshot})
SET c.at = $at, c.rules = $rules, c.violations = $keys, c.count = size($keys),
    c.lines = $lines
"""
_LAST = """
MATCH (c:ArchitectureCheck {rules_repo: $repo})
WHERE c.checked_snapshot <> $snapshot
RETURN c.checked_snapshot AS snapshot, c.violations AS keys, c.rules AS rules,
       c.at AS at, c.lines AS lines
ORDER BY c.at DESC LIMIT 1
"""
_ONE = """
MATCH (c:ArchitectureCheck {rules_repo: $repo, checked_snapshot: $snapshot})
RETURN c.checked_snapshot AS snapshot, c.violations AS keys, c.rules AS rules,
       c.at AS at, c.lines AS lines
"""
_EXISTS = """
MATCH (f:File {repo_url: $repo, snapshot_id: $snapshot}) RETURN f LIMIT 1
"""


async def set_rules(service, repo_url, text_or_data, person="person"):
    """Replace the repository's rules (a YAML or JSON document)."""
    rules = parse_rules(text_or_data)
    await _write(service, _CLEAR_RULES, repo=repo_url)
    await _write(
        service,
        _SET_RULES,
        repo=repo_url,
        at=_now(),
        by=person,
        rules=[
            {"id": r["id"], "description": describe(r), "json": json.dumps(r)}
            for r in rules
        ],
    )
    return {"repo": repo_url, "rules": [f"{r['id']}: {describe(r)}" for r in rules]}


async def get_rules(service, repo_url):
    rows = await _read(service, _GET_RULES, repo=repo_url)
    return [json.loads(r["rule"]) for r in rows]


def _fingerprint(rules):
    return json.dumps(rules, sort_keys=True)


def _group(found):
    """One entry per violation (source, link, target), with every line the
    link is made on."""
    out = {}
    for v in found:
        entry = out.setdefault(v["key"], {**v, "link_lines": set()})
        if v.get("link_line"):
            entry["link_lines"].add((v.get("link_file"), v["link_line"]))
    return list(out.values())


def _line(v):
    where = (
        f"{v['from_file']}:{v['from_line']}" if v.get("from_line") else v["from_file"]
    )
    text = f"{where} {v['from_name']} {v['link']} {v['to_name']}"
    lines = sorted(v.get("link_lines") or ())
    if v.get("through"):
        at = ", ".join(f"{f}:{n}" for f, n in lines) or v.get("link_file") or ""
        text += f" (through {v['through']}, {at})"
    elif lines and [n for _, n in lines] != [v.get("from_line")]:
        text += (
            f" (line{'s' if len(lines) > 1 else ''} "
            + ", ".join(str(n) for _, n in lines)
            + ")"
        )
    return text


def _by_rule(rules, found):
    out = []
    grouped = _group(found)
    for rule in rules:
        mine = [v for v in grouped if v["rule"] == rule["id"]]
        if mine:
            out.append(
                {
                    "rule": f"{rule['id']}: {describe(rule)}",
                    "count": len(mine),
                    "violations": [_line(v) for v in mine],
                }
            )
    return out


async def check_rules(service, repo_url, snapshot_id, *, baseline=None, rules=None):
    """The rules checked on a snapshot, recorded, with drift against a
    baseline snapshot (by default the last other snapshot checked): the
    violations the snapshot added and the ones it removed."""
    rules = rules if rules is not None else await get_rules(service, repo_url)
    if not rules:
        raise ValueError(
            f"no architecture rules for {repo_url}; set them first (rules-set)"
        )
    if not await _read(service, _EXISTS, repo=repo_url, snapshot=snapshot_id):
        raise ValueError(f"no snapshot {snapshot_id!r} of {repo_url}")
    found = await violations(service, repo_url, snapshot_id, rules)
    grouped = _group(found)
    keys = [v["key"] for v in grouped]
    printed = _fingerprint(rules)
    out = {
        "repo": repo_url,
        "snapshot": snapshot_id,
        "rules": len(rules),
        "summary": f"{len(keys)} violation(s) of {len(rules)} rule(s).",
        "by_rule": _by_rule(rules, found),
    }
    # Drift: against the baseline as it is checked now when it is still in
    # the graph, else as its recorded check found it.
    before = None
    if baseline:
        if await _read(service, _EXISTS, repo=repo_url, snapshot=baseline):
            old = _group(await violations(service, repo_url, baseline, rules))
            before = {
                "snapshot": baseline,
                "keys": [v["key"] for v in old],
                "lines": [f"{v['rule']}: {_line(v)}" for v in old],
            }
        else:
            rows = await _read(service, _ONE, repo=repo_url, snapshot=baseline)
            if not rows:
                raise ValueError(f"no snapshot or recorded check {baseline!r}")
            before = rows[0]
    else:
        rows = await _read(service, _LAST, repo=repo_url, snapshot=snapshot_id)
        if rows and rows[0]["rules"] == printed:
            before = rows[0]
        elif rows:
            out["drift"] = (
                f"not compared with {rows[0]['snapshot']}: the rules changed since"
            )
    if before is not None:
        old = set(before["keys"] or ())
        added = [v for v in found if v["key"] not in old]
        removed = sorted(old - set(keys))
        out["drift"] = (
            f"Against {before['snapshot']}: {len({v['key'] for v in added})} new "
            f"violation(s), {len(removed)} gone."
        )
        if added:
            out["new_violations"] = _by_rule(rules, added)
        if removed:
            said = dict(zip(before["keys"] or (), before.get("lines") or ()))
            out["gone_violations"] = [said.get(k, k) for k in removed]
    await _write(
        service,
        _RECORD,
        repo=repo_url,
        snapshot=snapshot_id,
        at=_now(),
        rules=printed,
        keys=keys,
        lines=[f"{v['rule']}: {_line(v)}" for v in grouped],
    )
    return out


# ------------------------------------------------------------- plans

_NODE = """
UNWIND $names AS name
OPTIONAL MATCH (n:GraphNode {repo_url: $repo_url, snapshot_id: $snapshot_id,
                             qualified_name: name})
OPTIONAL MATCH (f:File {repo_url: $repo_url, snapshot_id: $snapshot_id,
                        path: coalesce(n.file_path, n.path, name)})
OPTIONAL MATCH (f)-[:PART_OF]->(c:Component)
RETURN name, labels(n) AS labels, n.name AS node_name,
       n.display_name AS display_name, coalesce(n.file_path, n.path, f.path) AS file,
       collect(DISTINCT c.name) + collect(DISTINCT c.root) AS components
"""
_ROOTS = """
MATCH (c:Component {repo_url: $repo_url, snapshot_id: $snapshot_id})
WHERE c.root IS NOT NULL
RETURN c.name AS name, c.root AS root
"""


def matches(selector, node):
    """Whether a node (``labels``, ``name``, ``display_name``, ``file``,
    ``components``) is in ``selector``, as the Cypher form decides."""
    if "path" in selector:
        if not any(
            re.fullmatch(glob_regex(p), node.get("file") or "")
            for p in selector["path"]
        ):
            return False
    if "name" in selector:
        if not any(
            re.fullmatch(glob_regex(p), n or "")
            for p in selector["name"]
            for n in (node.get("name"), node.get("display_name"))
        ):
            return False
    if "label" in selector and not set(selector["label"]) & set(
        node.get("labels") or ()
    ):
        return False
    if "component" in selector and not set(selector["component"]) & set(
        node.get("components") or ()
    ):
        return False
    return True


async def check_links(service, repo_url, snapshot_id, links, rules=None):
    """Proposed links checked against the repository's rules. Each link is
    ``{from, to, type}`` with qualified names (or names the plan adds), and
    may carry ``from_path``: where new or moved code will live. Returns the
    violations, one per link and rule: ``{rule, link, line}``."""
    rules = rules if rules is not None else await get_rules(service, repo_url)
    if not rules or not links:
        return []
    names = sorted({x for link in links for x in (link["from"], link["to"]) if x})
    rows = {
        r["name"]: r
        for r in await _read(
            service, _NODE, names=names, repo_url=repo_url, snapshot_id=snapshot_id
        )
    }
    roots = await _read(service, _ROOTS, repo_url=repo_url, snapshot_id=snapshot_id)

    def node(name, path=None):
        row = rows.get(name) or {}
        found = bool(row.get("labels"))
        file = path or row.get("file")
        components = [c for c in row.get("components") or () if c] if found else []
        if path or not found:
            # New or moved code belongs where it will live: the components
            # whose root holds that path.
            components = [
                x
                for r in roots
                if file
                and (
                    r["root"] in ("", ".")
                    or file.startswith(r["root"].rstrip("/") + "/")
                )
                for x in (r["name"], r["root"])
                if x
            ]
        return {
            "labels": row.get("labels") or [],
            "name": row.get("node_name") or name.rsplit("::", 1)[-1],
            "display_name": row.get("display_name"),
            "file": file,
            "components": components,
        }

    out = []
    for link in links:
        source = node(link["from"], link.get("from_path"))
        target = node(link["to"])
        kind = link.get("type") or "LINK"
        for rule in rules:
            if rule.get("via") and kind not in rule["via"]:
                continue
            if not rule.get("via") and kind in CONTAINMENT:
                continue
            if rule.get("except") and matches(rule["except"], source):
                continue
            if matches(rule["from"], source) and matches(rule["to"], target):
                where = source["file"] or "(new code)"
                out.append(
                    {
                        "rule": rule["id"],
                        "step": link.get("step"),
                        "file": source["file"],
                        "name": source["name"],
                        "type": kind,
                        "to": target["display_name"] or target["name"],
                        "line": f"{where} {source['name']} {kind} "
                        f"{target['display_name'] or target['name']}: breaks "
                        f"{rule['id']} ({describe(rule)})"
                        + (f", step {link['step']}" if link.get("step") else ""),
                    }
                )
    return out


_MOVED = """
UNWIND $moves AS m
MATCH (n:GraphNode {repo_url: $repo_url, snapshot_id: $snapshot_id,
                    qualified_name: m.qn})-[r]->(b)
WHERE NOT type(r) IN $containment AND b.repo_url = $repo_url
RETURN m.qn AS from, m.to AS from_path, m.step AS step, type(r) AS type,
       coalesce(b.qualified_name, b.path, b.name) AS to
"""


async def moved_links(service, repo_url, snapshot_id, moves):
    """The links code keeps when it moves: ``moves`` is ``[{qn, to, step}]``
    (``to`` the path it moves to); each existing outgoing link becomes a
    proposed link from the new place."""
    if not moves:
        return []
    return await _read(
        service,
        _MOVED,
        moves=moves,
        repo_url=repo_url,
        snapshot_id=snapshot_id,
        containment=list(CONTAINMENT),
    )
