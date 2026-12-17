"""The table each model struct that sqlc generates for Go stands for.

sqlc reads a project's schema (the ``schema`` files or folders of each
package in its config) and writes, in the package's output folder, one
``models.go`` (``output_models_file_name``) with a struct per table and per
view: one field per column, in column order, named by sqlc's StructName
(the column name split at characters other than letters and digits, each
part title-cased, with the config's ``rename`` map applied first) and,
with ``emit_db_tags``, tagged ``db:"<column>"``.

The link is read from the generator's own config and output: a struct of a
package's models file stands for the table of that package's schema whose
columns give exactly the struct's fields (by the db tag where the field has
one, else by StructName compared without case), when exactly one table
does. The struct's or table's name is never compared."""

from __future__ import annotations

import os
import posixpath
import re
from dataclasses import dataclass, field

CONFIG_NAMES = ("sqlc.yaml", "sqlc.yml", "sqlc.json")


@dataclass(frozen=True)
class SqlcPackage:
    config: str
    # Repository-relative schema files or folders.
    schema: tuple
    models_file: str
    rename: dict = field(default_factory=dict, hash=False, compare=False)


@dataclass(frozen=True)
class ModelStruct:
    file: str
    name: str
    line: int
    column: int
    # (field name without case, db tag column or None) per field.
    fields: tuple


def _strings(value):
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [v for v in value if isinstance(v, str)]
    return []


def read_config(path, text):
    """The Go packages of one sqlc config (version 1 ``packages`` or
    version 2 ``sql`` entries with a ``gen.go`` block), paths relative to
    the repository. [] when the file does not parse as YAML/JSON."""
    import yaml

    try:
        data = yaml.safe_load(text)
    except (yaml.YAMLError, ValueError):
        return []
    if not isinstance(data, dict):
        return []
    base = posixpath.dirname(path)

    def relative(p):
        return posixpath.normpath(posixpath.join(base, p))

    top_rename = data.get("rename") if isinstance(data.get("rename"), dict) else {}
    found = []
    entries = []
    for package in data.get("packages") or ():
        if isinstance(package, dict):
            entries.append((package, package))
    for entry in data.get("sql") or ():
        if not isinstance(entry, dict):
            continue
        go = (
            (entry.get("gen") or {}).get("go")
            if isinstance(entry.get("gen"), dict)
            else None
        )
        if isinstance(go, dict):
            entries.append((entry, go))
    for entry, go in entries:
        out = go.get("out") if "out" in go else go.get("path")
        schema = _strings(entry.get("schema"))
        if not isinstance(out, str) or not schema:
            continue
        name = go.get("output_models_file_name") or "models.go"
        rename = dict(top_rename)
        if isinstance(go.get("rename"), dict):
            rename.update(go["rename"])
        found.append(
            SqlcPackage(
                path,
                tuple(relative(s) for s in schema),
                relative(posixpath.join(out, name)),
                {str(k): str(v) for k, v in rename.items()},
            )
        )
    return found


def find_configs(root, kept_directories, is_test):
    """(path, text) of every sqlc config in the repository."""
    found = []
    for directory, dirs, names in os.walk(root):
        dirs[:] = kept_directories(directory, dirs)
        for name in sorted(names):
            if name not in CONFIG_NAMES:
                continue
            path = os.path.relpath(os.path.join(directory, name), root).replace(
                os.sep, "/"
            )
            if is_test(path):
                continue
            try:
                with open(os.path.join(directory, name), encoding="utf-8") as f:
                    found.append((path, f.read()))
            except (OSError, UnicodeDecodeError):
                continue
    return found


def struct_name_key(name, rename=None):
    """sqlc's StructName of a column, compared without case."""
    if rename and rename.get(name):
        return rename[name].lower()
    return re.sub(r"[^0-9a-z]", "", name.lower())


def _field_key(name):
    return re.sub(r"[^0-9a-z]", "", name.lower())


_DB_TAG = re.compile(r'\bdb:"([^",]*)')


def model_structs(tree, content, file):
    """The struct types a Go file declares at its top level, each with its
    fields' keys: the db tag's column where the field has one, else the
    field name without case. Structs with an embedded field are left out
    (sqlc never embeds)."""
    found = []

    def text(node):
        return content[node.start_byte : node.end_byte].decode("utf-8", "replace")

    for declaration in tree.root_node.named_children:
        if declaration.type != "type_declaration":
            continue
        for spec in declaration.named_children:
            if spec.type != "type_spec":
                continue
            body = spec.child_by_field_name("type")
            name = spec.child_by_field_name("name")
            if body is None or body.type != "struct_type" or name is None:
                continue
            fields, embedded = [], False
            for listing in body.named_children:
                for item in listing.named_children:
                    if item.type != "field_declaration":
                        continue
                    names = [
                        c for c in item.named_children if c.type == "field_identifier"
                    ]
                    if not names:
                        embedded = True
                        continue
                    tag = item.child_by_field_name("tag")
                    column = _DB_TAG.search(text(tag)) if tag is not None else None
                    for n in names:
                        fields.append(
                            (_field_key(text(n)), column.group(1) if column else None)
                        )
            if embedded or not fields:
                continue
            found.append(
                ModelStruct(
                    file,
                    text(name),
                    name.start_point.row + 1,
                    name.start_point.column,
                    tuple(fields),
                )
            )
    return found


def _in_schema(path, schema):
    return any(path == s or path.startswith(s.rstrip("/") + "/") for s in schema)


def match_models(packages, structs_by_file, tables):
    """[(struct, table)] and counts. ``tables`` holds the replayed tables
    (with ``file`` and ``columns`` of (name, file, line)) whose columns are
    all known; a struct matches the one table of its package's schema whose
    columns give its fields."""
    links, counts = [], {"linked": 0, "no_table": 0, "ambiguous": 0}
    for package in packages:
        candidates = [t for t in tables if _in_schema(t.file, package.schema)]
        if not candidates:
            continue
        for struct in structs_by_file.get(package.models_file, ()):
            tagged = all(tag is not None for _, tag in struct.fields)
            wanted = sorted(
                tag.lower() if tagged else name for name, tag in struct.fields
            )
            hits = []
            for table in candidates:
                columns = sorted(
                    c.lower() if tagged else struct_name_key(c, package.rename)
                    for c, _, _ in table.columns
                )
                if columns == wanted:
                    hits.append(table)
            if len(hits) == 1:
                counts["linked"] += 1
                links.append((struct, hits[0]))
            else:
                counts["ambiguous" if hits else "no_table"] += 1
    return links, counts
