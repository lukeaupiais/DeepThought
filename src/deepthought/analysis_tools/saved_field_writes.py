"""Field writes that reach the table only once the object is saved.

Many ORMs store an object's fields only when the object is handed to a save
(GORM's ``Create``/``Save``/``Updates``, Django's ``save()``): assigning a
field changes the object in memory. A data tool marks such a column write
``until_saved``. This pass, run when tool outputs are combined (the calls
come from another tool), keeps it only where the object can still reach a
write of that table: the function that assigns the field, at or after the
assignment, calls code that writes the table (through calls and interface
dispatch, a few levels down); else one of its callers, at or after the call,
does, where the object is there after the call: the caller handed it in (a
parameter or the receiver, from ``field_store_lines``) or keeps the call's
result (two levels up, for helpers that fill in or blank an object their
caller then stores or sends). A field blanked before the object is sent in
a reply, after it was stored, is no column write.

A write is left out only where that code does reach the table elsewhere (it
reads or writes it, through calls): code whose own table calls are not
resolved, or that has no call facts at all, keeps every write. The write's
place is the start of its statement, so a struct literal written over
several lines inside a call counts from the call.
"""

from collections import defaultdict

# Calls down from a call site to a write of the table.
_DOWN = 3
# Callers up from the assigning function.
_UP = 2


def _line(rel):
    line = rel.properties.get("line")
    return line if isinstance(line, int) else None


def saved_field_writes(nodes, relationships):
    """The ``until_saved`` WRITES_COLUMN relationships to leave out, and
    counts ``{"kept": n, "left_out": n}``."""
    tables = {
        node.properties["qualified_name"]
        for node in nodes
        if "DbTable" in node.labels
    } | {
        rel.source_match["qualified_name"]
        for rel in relationships
        if rel.type == "HAS_COLUMN" and "DbTable" in rel.source_labels
    }
    stores = {
        node.properties["qualified_name"]: node.properties.get("field_store_lines")
        for node in nodes
        if node.properties.get("field_store_lines")
    }
    held = []
    table_of = {}
    calls_out = defaultdict(list)
    callers = defaultdict(list)
    down = defaultdict(set)
    writes = defaultdict(list)
    reads = defaultdict(set)
    for rel in relationships:
        source = rel.source_match["qualified_name"]
        target = rel.target_match["qualified_name"]
        if rel.type == "HAS_COLUMN" and source in tables:
            table_of[target] = source
        elif rel.type == "CALLS":
            line = _line(rel)
            calls_out[source].append((line, target))
            callers[target].append(
                (source, line, rel.properties.get("result_use") != "dropped")
            )
            down[source].add(target)
        elif rel.type == "DISPATCHES_TO":
            down[source].add(target)
        elif rel.type == "WRITES" and target in tables:
            writes[source].append((_line(rel), target))
        elif rel.type == "READS" and target in tables:
            reads[source].add(target)
        elif rel.type == "WRITES_COLUMN":
            if rel.properties.get("until_saved"):
                held.append(rel)
            else:
                writes[source].append((_line(rel), ("column", target)))
    if not held:
        return [], {}
    # Column writes that are not held write their column's table.
    for source, found in writes.items():
        writes[source] = [
            (line, table_of.get(t[1]) if isinstance(t, tuple) else t)
            for line, t in found
        ]
    up = defaultdict(set)
    for source, targets in down.items():
        for target in targets:
            up[target].add(source)
    reaching = {}

    def users_of(table):
        """Declarations that read or write ``table`` themselves or through
        calls and dispatch at most ``_DOWN`` levels down."""
        key = ("uses", table)
        if key not in reaching:
            found = writers_of(table) | {s for s, r in reads.items() if table in r}
            frontier = set(found)
            for _ in range(_DOWN):
                frontier = {c for t in frontier for c in up[t]} - found
                found |= frontier
            reaching[key] = found
        return reaching[key]

    def writers_of(table):
        """Declarations that write ``table`` themselves or through calls
        and dispatch at most ``_DOWN`` levels down."""
        if table not in reaching:
            found = {s for s, w in writes.items() if any(t == table for _, t in w)}
            frontier = set(found)
            for _ in range(_DOWN):
                frontier = {c for t in frontier for c in up[t]} - found
                found |= frontier
            reaching[table] = found
        return reaching[table]

    def given(holder, line):
        """Whether the object written at ``line`` of ``holder`` came from
        its caller (a parameter or the receiver), from ``field_store_lines``;
        True when that is not known."""
        kinds = None
        for entry in stores.get(holder) or ():
            at, _, found = str(entry).partition(":")
            if at == str(line):
                kinds = found
        if kinds is None:
            return True
        return any(k.startswith("p") or k == "r" for k in kinds.split(","))

    def saved(holder, line, table, depth, skip=None, passed_in=True):
        """None when the object can reach a write of ``table``; else
        whether the code it was walked through reaches the table at all:
        True (left out) only then, as code whose own table calls are not
        resolved says nothing by missing a write."""
        found = writers_of(table)
        if any(
            t == table and (line is None or w is None or w >= line)
            for w, t in writes[holder]
        ):
            return None
        if any(
            target != skip
            and target in found
            and (line is None or at is None or at >= line)
            for at, target in calls_out[holder]
        ):
            return None
        seen = holder in users_of(table)
        if depth >= _UP:
            return seen
        # The object is in the caller after the call when the caller handed
        # it in, or the call's result (the object returned) is kept.
        for caller, at, kept in callers[holder]:
            if caller == holder or not (passed_in or kept):
                continue
            above = saved(caller, at, table, depth + 1, skip=holder, passed_in=False)
            if above is None:
                return None
            seen = seen or above
        return seen

    left_out, kept = [], 0
    for rel in held:
        holder = rel.source_match["qualified_name"]
        table = table_of.get(rel.target_match["qualified_name"])
        if (
            table is None
            or not (calls_out[holder] or callers[holder])
            or saved(
                holder,
                rel.properties.get("statement_line", _line(rel)),
                table,
                0,
                passed_in=given(holder, _line(rel)),
            )
            is not True
        ):
            kept += 1
        else:
            left_out.append(rel)
    return left_out, {"kept": kept, "left_out": len(left_out)}
