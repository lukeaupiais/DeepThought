"""Database tables that SQL migrations declare and Java code maps and accesses.

Three kinds of facts, each read from one file:

- ``CREATE TABLE`` statements in ``.sql`` files (``Ddl``).
- JPA entities: a class annotated ``@Entity`` from ``jakarta.persistence`` or
  ``javax.persistence``, mapped to the table its ``@Table(name = ...)`` names,
  or, without one, to the Spring Boot default physical name of the entity
  name (``PetType`` is ``pet_type``) (``Mapping``).
- Spring Data repositories: an interface extending a CRUD repository
  interface of ``org.springframework.data`` with an entity type argument
  (``Repository``).

A table belongs to the nearest package (see
``deepthought.analysis.tools.components.manifests``) of the file that declares
or maps it: one service's ``owners`` table is not another's. Names are compared
case-insensitively, without schema or quotes. SQL and JPQL that Java code runs
(``@Query``, ``createQuery``, JdbcTemplate and JdbcClient) name the tables they
read and write (``SqlUse``).
"""

from collections import Counter, defaultdict
from dataclasses import dataclass, field as _field, replace
import json
import logging
import posixpath
from pathlib import Path
import re

from deepthought.analysis.tools.service_contracts.routes.http import PLACEHOLDER
from deepthought.analysis.adapters.frameworks.spring.web import (
    _Imports,
    _Values,
    _annotations,
    _arguments,
    _package,
    _text,
)

# sqlglot warns on every statement it passes through as text; those are
# counted in the run's metrics (sql_text, ddl_readers) instead.
logging.getLogger("sqlglot").setLevel(logging.ERROR)

_PERSISTENCE = ("jakarta.persistence", "javax.persistence")
_SPRING_DATA = "org.springframework.data"
# Repository interfaces whose inherited methods read (and write) entities.
READ_WRITE_REPOSITORIES = {
    "CrudRepository",
    "ListCrudRepository",
    "JpaRepository",
    "ReactiveCrudRepository",
    "R2dbcRepository",
}
READ_ONLY_REPOSITORIES = {
    "PagingAndSortingRepository",
    "ListPagingAndSortingRepository",
    "ReactiveSortingRepository",
}

_COMMENT_OR_STRING = re.compile(r"--[^\n]*|/\*.*?\*/|'(?:[^']|'')*'", re.DOTALL)


@dataclass(frozen=True)
class Ddl:
    file: str
    line: int
    name: str
    schema: str | None = None
    # "sqlglot"; "postgres" for a CREATE TABLE no sqlglot dialect parses and
    # PostgreSQL's parser does; "tokens_not_parsed" when neither parses it.
    reader: str = "sqlglot"
    # The table's columns, each (name, file, line) of the statement that
    # declares it; complete only when ``columns_read`` (a parser read the
    # CREATE TABLE and every ALTER TABLE of its migration set).
    columns: tuple[tuple[str, str, int], ...] = ()
    columns_read: bool = False


@dataclass(frozen=True)
class Mapping:
    file: str
    entity_id: str
    entity: str  # qualified class name
    name: str
    explicit: bool
    line: int
    column: int
    # The member annotated @JoinTable or @CollectionTable, for a table the
    # entity's associations use rather than the entity's own table.
    member: str | None = None
    # The JPA entity name (JPQL names entities by it), for the own table.
    entity_name: str | None = None


@dataclass(frozen=True)
class Repository:
    file: str
    repository_id: str
    entity: str  # the type argument as written
    candidates: tuple[str, ...]  # qualified names it may denote
    writes: bool
    line: int
    column: int


# A table name written as text the code does not fix followed by a literal
# name (``tablePrefix + "blocks"``, ``f"{prefix}users"``).
_PREFIXED = re.compile(r"^\x00([A-Za-z_][\w$#]*)$")


def table_key(name):
    """The comparison form of a table name: unquoted, lower case."""
    if name[:1] in '"`[' and len(name) >= 2:
        name = name[1:-1]
    return name.lower()


def column_key(node):
    """A column's name as the database keeps it: a quoted identifier as
    written, an unquoted one folded to lower case."""
    from sqlglot import exp

    identifier = node if isinstance(node, exp.Identifier) else node.this
    if isinstance(identifier, exp.Identifier) and identifier.quoted:
        return identifier.name
    return node.name.lower()


def _blank(match):
    return re.sub(r"[^\n]", " ", match.group(0))


# Dialects sqlglot tries for schema files, in order. ClickHouse is read
# here only: its DDL (engines, codecs) is in migrations, its queries are not.
DDL_DIALECTS = ("postgres", "mysql", "sqlite", "tsql", "oracle", "clickhouse", None)


def extract_ddl(file, content: bytes):
    """The permanent tables a SQL file's CREATE TABLE statements declare.

    The file is split into statements by sqlglot's tokenizer (so semicolons
    in strings, comments and dollar-quoted bodies do not split it) and each
    statement holding CREATE and TABLE tokens is parsed by sqlglot in the
    first of DDL_DIALECTS that accepts it. A CREATE TABLE statement no
    dialect parses (syntax sqlglot does not know yet, or invalid SQL) is
    read from its tokens with ``reader="tokens_not_parsed"``. Temporary
    tables are not part of the schema. None when the file is not UTF-8 or
    no dialect tokenizes it."""
    from sqlglot.tokens import TokenType

    split = _ddl_statements(content)
    if split is None:
        return None
    text, statements = split
    found = []
    for statement in statements:
        types = {t.token_type for t in statement}
        if TokenType.CREATE not in types or TokenType.TABLE not in types:
            continue
        start, end = statement[0].start, statement[-1].end + 1
        offset = text.count("\n", 0, start)
        parsed = _sqlglot_ddl(text[start:end])
        reader = "sqlglot"
        if parsed is None:
            parsed, reader = _postgres_ddl(text[start:end]), "postgres"
        if parsed is None:
            table = _token_ddl(statement)
            if table is not None:
                name, schema, line = table
                found.append(Ddl(file, line, name, schema, "tokens_not_parsed"))
            continue
        found.extend(
            Ddl(
                file,
                line + offset,
                name,
                schema,
                reader,
                columns=tuple((column, file, at + offset) for column, at in columns),
                columns_read=complete,
            )
            for line, name, schema, columns, complete in parsed
        )
    return found


# Words that open a table's index or constraint clause (MySQL's INDEX name
# (cols), KEY, FULLTEXT ...), which a dialect without them reads as a column
# of that name whose type is the index's name.
_TABLE_CLAUSE_WORDS = frozenset(
    {
        "index",
        "key",
        "fulltext",
        "spatial",
        "unique",
        "constraint",
        "primary",
        "foreign",
        "check",
    }
)


def _table_clause_word(column):
    """Whether a column definition sqlglot read is an index or constraint
    clause: its name an unquoted word that opens one, its type no type
    SQL defines (the clause's name, ``INDEX t_idx (col)``). A column named
    ``key`` with a type is a column."""
    from sqlglot import exp

    kind = column.args.get("kind")
    return (
        not getattr(column.this, "quoted", False)
        and column.name.lower() in _TABLE_CLAUSE_WORDS
        and (kind is None or kind.this == exp.DataType.Type.USERDEFINED)
    )


def _postgres_ddl(text):
    """(line, name, schema, columns, complete) of the permanent table a
    CREATE TABLE statement declares, read by PostgreSQL's own parser
    (libpg_query, through pglast), columns as in _sqlglot_ddl; complete is
    False for a table that takes columns from elsewhere (LIKE, INHERITS,
    PARTITION OF, OF type). [] for a temporary table, None when the parser
    does not read ``text`` as one CREATE TABLE."""
    from pglast import parse_sql
    from pglast.parser import ParseError

    try:
        parsed = parse_sql(text)
    except ParseError:
        return None
    if len(parsed) != 1 or type(parsed[0].stmt).__name__ != "CreateStmt":
        return None
    statement = parsed[0].stmt
    relation = statement.relation
    if relation.relpersistence == "t":
        return []

    def line(location):
        return text.count("\n", 0, max(location or 0, 0)) + 1

    columns, complete = (
        [],
        not (statement.inhRelations or statement.partbound or statement.ofTypename),
    )
    for element in statement.tableElts or ():
        kind = type(element).__name__
        if kind == "ColumnDef":
            columns.append((element.colname, line(element.location)))
        elif kind == "TableLikeClause":
            complete = False
    return [
        (
            line(relation.location),
            relation.relname.lower(),
            relation.schemaname.lower() if relation.schemaname else None,
            tuple(columns),
            complete,
        )
    ]


# psql's COPY ... FROM STDIN, which pg_dump writes for each table's rows:
# the lines after it, up to a line holding only \., are data, not SQL.
_COPY_FROM_STDIN = re.compile(r"\s*COPY\b.*\bFROM\s+STDIN\b.*;\s*$", re.IGNORECASE)


def _without_copy_data(text):
    """``text`` with the data lines of each COPY ... FROM STDIN blanked, so
    line numbers stay the same and the rows (tab-separated values with
    unbalanced quotes) are not read as SQL."""
    if "\\." not in text:
        return text
    lines = text.split("\n")
    inside = False
    for number, line in enumerate(lines):
        if inside:
            inside = line.rstrip("\r") != "\\."
            lines[number] = ""
        elif _COPY_FROM_STDIN.match(line):
            inside = True
    return "\n".join(lines)


# The comments with which migration runners that keep a migration's undo in
# the same file as the migration split the two (the markers sqlc's own
# schema reader stops at): goose (-- +goose Up / -- +goose Down),
# sql-migrate (-- +migrate Up / Down), dbmate (-- migrate:up / down) and
# tern (---- create above / drop below ----, the undo to the end).
_IN_FILE_DOWN = re.compile(
    r"\s*(?:--\s*\+(?:goose|migrate)\s+down\b|--\s*migrate:down\b"
    r"|----\s*create above\s*/\s*drop below\s*----)",
    re.IGNORECASE,
)
_IN_FILE_UP = re.compile(
    r"\s*(?:--\s*\+(?:goose|migrate)\s+up\b|--\s*migrate:up\b)", re.IGNORECASE
)


def _without_rollback(text):
    """``text`` with the undo sections of a migration file blanked: the
    lines from a down marker of _IN_FILE_DOWN up to the next up marker or
    the end of the file. Line numbers stay the same. The undo runs only
    when the migration is rolled back, so it is not part of the schema the
    migrations build (as is_rollback_migration says of a whole file)."""
    if "down" not in text.lower() and "drop below" not in text.lower():
        return text
    lines = text.split("\n")
    inside = False
    for number, line in enumerate(lines):
        if _IN_FILE_DOWN.match(line):
            inside = True
        elif inside and _IN_FILE_UP.match(line):
            inside = False
        if inside:
            lines[number] = ""
    return "\n".join(lines)


# A template action in SQL a program renders before running it: Go's
# text/template (``{{.prefix}}``, ``{{if .postgres}}``) and Jinja's
# ``{{ }}`` and ``{% %}``.
_TEMPLATE_ACTION = re.compile(r"\{\{-?(.*?)-?\}\}|\{%-?(.*?)-?%\}", re.DOTALL)
_TEMPLATE_OPEN = re.compile(r"^\s*(if|with|range|for|block|define)\b")
_TEMPLATE_BRANCH = re.compile(r"^\s*(else|elif)\b")
_TEMPLATE_CLOSE = re.compile(r"^\s*(end\w*)\b")


def _without_template(text):
    """SQL template text as its first branch renders it: every action is
    dropped (a configured name prefix, ``{{.prefix}}users``, leaves the
    name), and of a conditional only the text before its first ``else``
    is kept. Line breaks in dropped text are kept, so lines still count."""
    if "{{" not in text and "{%" not in text:
        return text
    out, kept, position = [], [True], 0
    for match in _TEMPLATE_ACTION.finditer(text):
        between = text[position : match.start()]
        out.append(between if all(kept) else "\n" * between.count("\n"))
        out.append("\n" * match.group(0).count("\n"))
        position = match.end()
        action = match.group(1) if match.group(1) is not None else match.group(2)
        if _TEMPLATE_OPEN.match(action):
            kept.append(True)
        elif _TEMPLATE_BRANCH.match(action) and len(kept) > 1:
            kept[-1] = False
        elif _TEMPLATE_CLOSE.match(action) and len(kept) > 1:
            kept.pop()
    tail = text[position:]
    out.append(tail if all(kept) else "\n" * tail.count("\n"))
    return "".join(out)


def _ddl_statements(content: bytes):
    """(text, statements) of a SQL file, each statement a list of sqlglot
    tokens split at semicolons, or None when the file is not UTF-8 or no
    sqlglot dialect tokenizes it. The rows of a psql COPY ... FROM
    STDIN (a pg_dump file) and the undo sections of a migration file
    (_without_rollback) are blank lines in ``text``."""
    import sqlglot
    from sqlglot.errors import SqlglotError
    from sqlglot.tokens import TokenType

    try:
        text = _without_rollback(
            _without_template(_without_copy_data(content.decode("utf-8")))
        )
    except UnicodeDecodeError:
        return None
    tokens = None
    # Splitting needs only tokens: when none of DDL_DIALECTS tokenizes the
    # file (another warehouse's syntax, such as Snowflake's stage names in
    # a COPY or PUT), every other dialect sqlglot ships is tried, in name
    # order; the statements are still parsed with DDL_DIALECTS.
    others = sorted(str(d.value) for d in sqlglot.Dialects if d.value)
    for dialect in (*DDL_DIALECTS, *(d for d in others if d not in DDL_DIALECTS)):
        try:
            tokens = sqlglot.Dialect.get_or_raise(dialect).tokenize(text)
        except (SqlglotError, ValueError):
            continue
        break
    if tokens is None:
        return None
    statements, current = [], []
    for token in tokens:
        if token.token_type == TokenType.SEMICOLON:
            statements.append(current)
            current = []
        else:
            current.append(token)
    statements.append(current)
    return text, statements


@dataclass(frozen=True)
class ForeignKey:
    """A foreign key a schema declares: ``table`` references ``references``."""

    file: str
    line: int
    table: str
    references: str
    columns: tuple[str, ...] = ()
    referenced_columns: tuple[str, ...] = ()
    on_delete: str | None = None
    name: str | None = None


@dataclass(frozen=True)
class ForeignKeyDrop:
    """A statement that removes foreign keys: ALTER TABLE ``table`` DROP
    CONSTRAINT / DROP FOREIGN KEY ``constraint``, or DROP TABLE ``table``
    (``constraint`` None), which takes the keys of and to the table."""

    file: str
    line: int
    table: str
    constraint: str | None = None


@dataclass(frozen=True)
class TableRename:
    """ALTER TABLE ``table`` RENAME TO ``new_name``."""

    file: str
    line: int
    table: str
    new_name: str


@dataclass(frozen=True)
class ColumnChange:
    """ALTER TABLE ``table`` ADD ``column`` (``action`` "add"), DROP COLUMN
    (``"drop"``), or RENAME COLUMN / MySQL's CHANGE (``"rename"``, to
    ``new_name``)."""

    file: str
    line: int
    table: str
    action: str
    column: str
    new_name: str | None = None


_COLUMN_WORDS = frozenset({"ADD", "DROP", "RENAME", "CHANGE", "MODIFY", "COLUMN"})


def _runs_plpgsql(statement):
    """Whether a statement's tokens begin a DO block or CREATE [OR
    REPLACE] FUNCTION or PROCEDURE."""
    words = [t.text.upper() for t in statement[:4]]
    return words[0] == "DO" or (
        words[0] == "CREATE" and bool({"FUNCTION", "PROCEDURE"} & set(words))
    )


def _altered_table(statement):
    """The table an ALTER TABLE statement's tokens name (ALTER TABLE, an
    optional IF EXISTS and ONLY, then a dotted name), or None."""
    words = [t.text for t in statement[2:]]
    while words and words[0].upper() in ("IF", "EXISTS", "ONLY"):
        words.pop(0)
    if not words:
        return None
    name = words[0]
    while len(words) >= 3 and words[1] == ".":
        name = words[2]
        words = words[2:]
    return table_key(name)


_ALTER_TABLE = re.compile(r"\bALTER\s+TABLE\b", re.IGNORECASE)
_ALTER = re.compile(r"\bALTER\b", re.IGNORECASE)


def _plpgsql_statements(text):
    """Whether a DO block's or a PL/pgSQL function's statement runs when
    the migration does, and (line, SQL, dynamic) of each statement its
    body runs, read by libpg_query (pglast); lines are 1-based in
    ``text``, and for a dynamic EXECUTE the SQL is the expression that
    builds the statement. None when ``text`` is not one such statement that
    pglast parses."""
    from pglast import parse_plpgsql, parse_sql
    from pglast.parser import ParseError

    try:
        parsed = parse_sql(text)
    except ParseError:
        return None
    if len(parsed) != 1:
        return None
    statement = parsed[0].stmt
    kind = type(statement).__name__
    if kind == "DoStmt":
        options = {o.defname: o for o in statement.args or ()}
        language = options.get("language")
        if language is not None and language.arg.sval.lower() != "plpgsql":
            return None
        body = options.get("as")
        if body is None:
            return None
        # The body opens after its dollar quote; PL/pgSQL numbers the
        # lines of the wrapped function from that line.
        quote = text.index("$", body.arg_location) if "$" in text else -1
        base = text.count("\n", 0, max(quote, 0))
        function = (
            "CREATE FUNCTION __do() RETURNS void AS $__do$"
            + body.arg.sval
            + "$__do$ LANGUAGE plpgsql"
        )
        runs = True
    elif kind == "CreateFunctionStmt":
        options = {o.defname: o for o in statement.options or ()}
        language = options.get("language")
        if language is None or language.arg.sval.lower() != "plpgsql":
            return None
        body = options.get("as")
        if body is None:
            return None
        quote = text.index("$", body.arg_location) if "$" in text else -1
        base = text.count("\n", 0, max(quote, 0))
        function, runs = text, False
    else:
        return None
    try:
        tree = parse_plpgsql(function)
    except ParseError:
        return None
    found = []
    stack = [tree]
    while stack:
        node = stack.pop()
        if isinstance(node, list):
            stack.extend(reversed(node))
            continue
        if not isinstance(node, dict):
            continue
        for key, value in node.items():
            if key == "PLpgSQL_stmt_execsql":
                query = value["sqlstmt"]["PLpgSQL_expr"]["query"]
                found.append((base + value.get("lineno", 1) - 1, query, False))
            elif key == "PLpgSQL_stmt_dynexecute":
                query = value["query"]["PLpgSQL_expr"]["query"]
                found.append((base + value.get("lineno", 1) - 1, query, True))
            stack.append(value)
    return runs, found


def _postgres_column_changes(text):
    """(table, action, column, new name) of each column an ALTER TABLE
    statement adds, drops or renames, read by PostgreSQL's own parser
    (libpg_query, through pglast), which keeps quoted names' case and
    folds unquoted ones; None when it does not parse ``text`` as one ALTER
    TABLE or column rename."""
    from pglast import parse_sql
    from pglast.enums import AlterTableType, ObjectType
    from pglast.parser import ParseError

    try:
        parsed = parse_sql(text)
    except ParseError:
        return None
    if len(parsed) != 1:
        return None
    statement = parsed[0].stmt
    kind = type(statement).__name__
    relation = getattr(statement, "relation", None)
    if relation is None or kind not in ("AlterTableStmt", "RenameStmt"):
        return None
    table = relation.relname.lower()
    if kind == "RenameStmt":
        if statement.renameType != ObjectType.OBJECT_COLUMN:
            return []
        return [(table, "rename", statement.subname, statement.newname)]
    found = []
    for command in statement.cmds or ():
        if command.subtype == AlterTableType.AT_AddColumn:
            found.append((table, "add", command.def_.colname, None))
        elif command.subtype == AlterTableType.AT_DropColumn:
            found.append((table, "drop", command.name, None))
    return found


def _column_rename(tree):
    """(old, new) column names of PostgreSQL's ``ALTER TABLE t RENAME a TO
    b`` (COLUMN left out), which sqlglot reads as a table rename to ``a``
    followed by a stray ``TO b`` option; None for any other statement."""
    from sqlglot import exp

    actions = tree.args.get("actions") or ()
    options = [
        o for o in tree.args.get("options") or () if isinstance(o, exp.ToTableProperty)
    ]
    if (
        len(actions) == 1
        and isinstance(actions[0], exp.AlterRename)
        and isinstance(actions[0].this, exp.Table)
        and len(options) == 1
        and isinstance(options[0].this, exp.Table)
    ):
        return actions[0].this.this, options[0].this.this
    return None


def extract_column_changes(file, content: bytes):
    """(changes, statements not parsed) of a SQL file's ALTER TABLE
    statements that add, drop or rename columns, read by sqlglot in the
    first of DDL_DIALECTS that parses each, else by PostgreSQL's parser.
    The statements a DO block runs are read the same way, from libpg_query's
    PL/pgSQL parse. An ALTER TABLE statement neither parses whose words may
    change columns (ADD, DROP, RENAME, CHANGE, MODIFY, COLUMN), a column
    change in a function body (it runs only if called) and a dynamic
    EXECUTE whose expression holds ALTER are not read; their (line, table)
    is returned, table from the tokens or None, since that table's columns
    are then unknown. None when the file is not UTF-8 or no dialect
    tokenizes it."""
    import sqlglot
    from sqlglot import exp
    from sqlglot.errors import SqlglotError
    from sqlglot.tokens import TokenType

    split = _ddl_statements(content)
    if split is None:
        return None
    text, statements = split
    found, unparsed = [], []
    for statement in statements:
        if statement and _runs_plpgsql(statement):
            start, end = statement[0].start, statement[-1].end + 1
            line = statement[0].line
            inner = _plpgsql_statements(text[start:end])
            if inner is None:
                if _ALTER_TABLE.search(text, start, end):
                    unparsed.append((line, None))
                continue
            runs, inner = inner
            for at, query, dynamic in inner:
                at += line
                if dynamic:
                    # The statement is built when it runs; one whose
                    # expression holds ALTER may change any table's columns.
                    if _ALTER.search(query):
                        unparsed.append((at, None))
                    continue
                read = extract_column_changes(file, query.encode())
                if read is None:
                    continue
                changes, missed = read
                if runs:
                    found.extend(replace(c, line=at) for c in changes)
                else:
                    # A function body runs only if something calls it.
                    unparsed.extend((at, c.table) for c in changes)
                unparsed.extend((at, table) for _, table in missed)
            continue
        if not statement or statement[0].token_type != TokenType.ALTER:
            continue
        if TokenType.TABLE not in {t.token_type for t in statement[:3]}:
            continue
        start, end = statement[0].start, statement[-1].end + 1
        line = statement[0].line
        for dialect in DDL_DIALECTS:
            try:
                trees = [
                    t
                    for t in sqlglot.parse(text[start:end], read=dialect)
                    if t is not None
                ]
            except (SqlglotError, ValueError, RecursionError):
                continue
            if trees and all(isinstance(t, exp.Alter) for t in trees):
                break
        else:
            # Syntax sqlglot does not know (ADD CONSTRAINT ... USING INDEX,
            # ALTER COLUMN ... SET STATISTICS): PostgreSQL's parser reads it.
            read = _postgres_column_changes(text[start:end])
            if read is not None:
                found.extend(
                    ColumnChange(file, line, table, action, column, new_name)
                    for table, action, column, new_name in read
                )
                continue
            words = {t.text.upper() for t in statement}
            if words & _COLUMN_WORDS:
                unparsed.append((line, _altered_table(statement)))
            continue
        for tree in trees:
            owner = tree.this
            if not isinstance(owner, exp.Table) or not owner.name:
                continue
            table = owner.name.lower()
            renamed = _column_rename(tree)
            if renamed is not None:
                found.append(
                    ColumnChange(
                        file,
                        line,
                        table,
                        "rename",
                        column_key(renamed[0]),
                        column_key(renamed[1]),
                    )
                )
                continue
            for action in tree.args.get("actions") or ():
                if isinstance(action, exp.ColumnDef) and action.name:
                    found.append(
                        ColumnChange(file, line, table, "add", column_key(action))
                    )
                elif (
                    isinstance(action, exp.Drop)
                    and (action.args.get("kind") or "").upper() == "COLUMN"
                ):
                    found.extend(
                        ColumnChange(file, line, table, "drop", column_key(c))
                        for c in action.args.get("tables") or ()
                        if c.name
                    )
                elif isinstance(action, exp.RenameColumn):
                    old, new = action.this, action.args.get("to")
                    if old is not None and new is not None:
                        found.append(
                            ColumnChange(
                                file,
                                line,
                                table,
                                "rename",
                                column_key(old),
                                column_key(new),
                            )
                        )
                elif isinstance(action, exp.ModifyColumn):
                    renamed = action.args.get("rename_from")
                    if renamed is not None and action.this is not None:
                        found.append(
                            ColumnChange(
                                file,
                                line,
                                table,
                                "rename",
                                column_key(renamed),
                                column_key(action.this),
                            )
                        )
    return found, unparsed


def extract_foreign_keys(file, content: bytes):
    """(foreign keys, lines not parsed) of a SQL file's CREATE TABLE and
    ALTER TABLE statements, read by sqlglot: a column's REFERENCES
    constraint and a table's FOREIGN KEY constraint, inline or added by
    ALTER TABLE ... ADD [CONSTRAINT] FOREIGN KEY. A statement with a
    REFERENCES token that no dialect parses is not read; its line is
    returned instead. Temporary tables are left out. None when the file is
    not UTF-8 or no dialect tokenizes it."""
    from sqlglot.tokens import TokenType

    split = _ddl_statements(content)
    if split is None:
        return None
    text, statements = split
    found, unparsed = [], []
    for statement in statements:
        types = {t.token_type for t in statement}
        if (
            TokenType.TABLE not in types
            or TokenType.REFERENCES not in types
            or not types & {TokenType.CREATE, TokenType.ALTER}
        ):
            continue
        start, end = statement[0].start, statement[-1].end + 1
        offset = text.count("\n", 0, start)
        keys = _sqlglot_foreign_keys(text[start:end])
        if keys is None:
            unparsed.append(statement[0].line)
            continue
        found.extend(ForeignKey(file, line + offset, *rest) for line, *rest in keys)
    return found, unparsed


def drizzle_foreign_keys(root, folder):
    """The foreign keys of the schema state drizzle-kit records for a
    migrations ``folder`` (relative to ``root``): the snapshot of the last
    entry of ``meta/_journal.json``, which drizzle-kit writes as the schema
    after every migration, so keys later migrations drop are not in it.
    Returns (snapshot path, keys), or (None, reason) when the journal or its
    last snapshot cannot be read."""
    meta = f"{folder}/meta" if folder else "meta"
    try:
        journal = json.loads((Path(root) / meta / "_journal.json").read_text("utf-8"))
        last = journal["entries"][-1]["idx"]
        snapshot = f"{meta}/{last:04d}_snapshot.json"
        text = (Path(root) / snapshot).read_text("utf-8")
        tables = json.loads(text)["tables"]
        keys = []
        for table in tables.values():
            for name, key in sorted((table.get("foreignKeys") or {}).items()):
                position = text.find(json.dumps(name))
                keys.append(
                    ForeignKey(
                        snapshot,
                        text.count("\n", 0, position) + 1 if position >= 0 else 1,
                        key["tableFrom"].lower(),
                        key["tableTo"].lower(),
                        tuple(c.lower() for c in key.get("columnsFrom") or ()),
                        tuple(c.lower() for c in key.get("columnsTo") or ()),
                        (key.get("onDelete") or "").upper() or None,
                    )
                )
    except (
        OSError,
        ValueError,
        KeyError,
        IndexError,
        TypeError,
        AttributeError,
    ) as error:
        return None, f"drizzle-kit snapshot of {folder or '.'}: {error!r}"
    return snapshot, keys


def _sqlglot_foreign_keys(text):
    """(line, table, references, columns, referenced columns, on delete) of
    each foreign key a statement declares, or None when no dialect parses
    it."""
    import sqlglot
    from sqlglot import exp
    from sqlglot.errors import SqlglotError

    def name(table):
        if isinstance(table, exp.Schema):
            table = table.this
        if not isinstance(table, exp.Table) or not isinstance(
            table.this, exp.Identifier
        ):
            return None
        return table.name.lower()

    for dialect in DDL_DIALECTS:
        try:
            trees = [t for t in sqlglot.parse(text, read=dialect) if t is not None]
        except (SqlglotError, ValueError, RecursionError):
            continue
        if not trees or any(isinstance(t, exp.Command) for t in trees):
            continue  # A statement sqlglot only passes through as text.
        found = []
        for tree in trees:
            if isinstance(tree, exp.Create):
                if (tree.args.get("kind") or "").upper() != "TABLE":
                    continue
                properties = tree.args.get("properties")
                if properties and any(
                    isinstance(p, exp.TemporaryProperty) for p in properties.expressions
                ):
                    continue
                owner = tree.this
            elif isinstance(tree, exp.Alter):
                if (tree.args.get("kind") or "").upper() != "TABLE":
                    continue
                owner = tree.this
            else:
                continue
            table = name(owner)
            if table is None:
                continue
            for reference in tree.find_all(exp.Reference):
                target = name(reference.this)
                if target is None:
                    continue
                referenced = tuple(
                    e.name.lower()
                    for e in getattr(reference.this, "expressions", None) or ()
                    if isinstance(reference.this, exp.Schema)
                )
                holder = reference.parent
                if isinstance(holder, exp.ForeignKey):
                    columns = tuple(e.name.lower() for e in holder.expressions)
                else:
                    column = reference.find_ancestor(exp.ColumnDef)
                    columns = (column.name.lower(),) if column else ()
                on_delete = next(
                    (
                        str(o)[len("ON DELETE ") :].upper()
                        for o in reference.args.get("options") or ()
                        if str(o).upper().startswith("ON DELETE ")
                    ),
                    None,
                )
                line = (
                    reference.this.this.this.meta.get("line", 1)
                    if isinstance(reference.this, exp.Schema)
                    else reference.this.this.meta.get("line", 1)
                )
                named = reference.parent
                if isinstance(named, exp.ForeignKey):
                    named = named.parent
                constraint = (
                    named.this.name.lower()
                    if isinstance(named, (exp.Constraint, exp.ColumnConstraint))
                    and isinstance(named.this, exp.Identifier)
                    else None
                )
                found.append(
                    (line, table, target, columns, referenced, on_delete, constraint)
                )
        return found
    return None


def extract_schema_changes(file, content: bytes):
    """(changes, lines not parsed) of a SQL file's statements that drop or
    rename what earlier statements declared, read by sqlglot: ALTER TABLE
    ... DROP CONSTRAINT, ALTER TABLE ... DROP FOREIGN KEY (MySQL) and DROP
    TABLE (ForeignKeyDrop), and ALTER TABLE ... RENAME TO (TableRename). A
    statement with a DROP or RENAME token that no dialect parses is not
    read; its line is returned. None when the file is not UTF-8 or no
    dialect tokenizes it."""
    import sqlglot
    from sqlglot import exp
    from sqlglot.errors import SqlglotError
    from sqlglot.tokens import TokenType

    split = _ddl_statements(content)
    if split is None:
        return None
    text, statements = split
    found, unparsed = [], []
    for statement in statements:
        types = {t.token_type for t in statement}
        # sqlglot tokenizes RENAME as a command: the rest of the statement
        # (MySQL's RENAME TABLE a TO b) is one string token.
        if not statement:
            continue
        renames = statement[0].token_type == TokenType.RENAME
        if not renames and (
            TokenType.TABLE not in types
            or not types & {TokenType.DROP, TokenType.RENAME}
        ):
            continue
        start, end = statement[0].start, statement[-1].end + 1
        line = statement[0].line
        for dialect in DDL_DIALECTS:
            try:
                trees = [
                    t
                    for t in sqlglot.parse(text[start:end], read=dialect)
                    if t is not None
                ]
            except (SqlglotError, ValueError, RecursionError):
                continue
            if not trees or any(isinstance(t, exp.Command) for t in trees):
                continue
            break
        else:
            unparsed.append(line)
            continue
        for tree in trees:
            if isinstance(tree, exp.Drop):
                if (tree.args.get("kind") or "").upper() != "TABLE":
                    continue
                found.extend(
                    ForeignKeyDrop(file, line, table.name.lower())
                    for table in tree.args.get("tables") or ()
                    if isinstance(table, exp.Table)
                )
            elif isinstance(tree, exp.Alter):
                owner = tree.this
                if (tree.args.get("kind") or "").upper() != "TABLE" or not (
                    isinstance(owner, exp.Table)
                ):
                    continue
                if _column_rename(tree) is not None:
                    continue  # a column rename (extract_column_changes)
                for action in tree.args.get("actions") or ():
                    if isinstance(action, exp.AlterRename) and isinstance(
                        action.this, exp.Table
                    ):
                        found.append(
                            TableRename(
                                file,
                                line,
                                owner.name.lower(),
                                action.this.name.lower(),
                            )
                        )
                        continue
                    if not isinstance(action, exp.Drop) or (
                        (action.args.get("kind") or "").upper()
                        not in ("CONSTRAINT", "FOREIGN KEY")
                    ):
                        continue
                    found.extend(
                        ForeignKeyDrop(
                            file, line, owner.name.lower(), named.name.lower()
                        )
                        for named in action.args.get("tables") or ()
                        if isinstance(named, exp.Table)
                    )
    return found, unparsed


_ROLLBACK_MIGRATION = re.compile(r"(?:^|[._-])down\.sql$", re.I)


_ROLLBACK_FOLDERS = {"down", "rollback", "rollbacks", "undo"}


def is_rollback_migration(path):
    """Whether a SQL file undoes a migration: golang-migrate and sqlx write
    <version>_<name>.down.sql, Diesel <version>_<name>/down.sql, and other
    runners (Umzug, plain SQL runners) keep the undo scripts in a down,
    rollback or undo folder of the migrations folder
    (migrations/down/<name>.sql). A rollback is not part of the schema the
    migrations build."""
    if _ROLLBACK_MIGRATION.search(posixpath.basename(path)):
        return True
    parts = [p.lower() for p in path.split("/")[:-1]]
    return any(
        part in _ROLLBACK_FOLDERS
        and any(p in _MIGRATION_FOLDERS for p in parts[:index])
        for index, part in enumerate(parts)
    )


_MIGRATION_FOLDERS = {"migrations", "migration", "migrate"}


_VERSION = re.compile(r"[A-Za-z]?(\d+)")


def parallel_migration_folders(paths):
    """The folders under a migrations folder that are migration sets of
    their own: its child folders (all the files below one, at any depth)
    holding a file whose leading version number a file of another child
    folder holds too. A migration tool refuses two migrations of one
    version, so such folders are not one sequence but alternatives, the
    same schema written for several databases
    (``migrations/postgres/0001_init.sql`` beside
    ``migrations/sqlite/0001_init.sql``). Folders whose versions never
    repeat across them (Flyway's subfolders of one sequence, Prisma's one
    folder per migration) stay one set."""
    versions = defaultdict(lambda: defaultdict(set))
    for path in paths:
        parts = path.split("/")
        for index in range(len(parts) - 2, -1, -1):
            if parts[index].lower() in _MIGRATION_FOLDERS:
                break
        else:
            continue
        if index + 2 >= len(parts):
            continue  # A file of the migrations folder itself.
        found = _VERSION.match(parts[-1])
        if found:
            parent = "/".join(parts[: index + 1])
            versions[parent][parts[index + 1]].add(int(found.group(1)))
    parallel = set()
    for parent, children in versions.items():
        seen = defaultdict(set)
        for child, numbers in children.items():
            for number in numbers:
                seen[number].add(child)
        repeated = {c for owners in seen.values() if len(owners) > 1 for c in owners}
        parallel.update(f"{parent}/{child}" for child in repeated)
    return frozenset(parallel)


def migration_set(path, parallel=frozenset()):
    """The folder whose SQL files apply one after another, in name order:
    the nearest folder of the path named migrations, migration or migrate
    (Prisma, sqlx, golang-migrate, Flyway's db/migration, Rails' db/migrate),
    or the file itself when it is in none. A folder of ``parallel``
    (``parallel_migration_folders``) under that folder is a set of its own."""
    folder = posixpath.dirname(path)
    while folder:
        if folder in parallel:
            return folder
        folder = posixpath.dirname(folder)
    parts = path.split("/")[:-1]
    for index in range(len(parts) - 1, -1, -1):
        if parts[index].lower() in _MIGRATION_FOLDERS:
            return "/".join(parts[: index + 1])
    return path


def _natural(path):
    return [
        (0, int(part), "") if part.isdigit() else (1, 0, part)
        for part in re.split(r"(\d+)", path)
    ]


def _postgres_key_name(key):
    """The name PostgreSQL gives an unnamed foreign key:
    <table>_<columns>_fkey, cut to 63 bytes (ChooseConstraintName)."""
    if not key.columns:
        return None
    label = f"{key.table}_{'_'.join(key.columns)}"
    return f"{label[: 63 - len('_fkey')]}_fkey"


def replay_foreign_keys(files):
    """The foreign keys left once each file's statements run in order.

    ``files`` holds (path, keys, changes) of the SQL files of one migration
    set (``migration_set``); they apply in natural name order (V2 before
    V10) and, within a file, in line order. A drop names a key by its
    constraint name, or by the name PostgreSQL gives an unnamed key; DROP
    TABLE takes the keys of and to the table, and RENAME TO moves them. Returns (keys, dropped count,
    drops that name no key read before them: DROP CONSTRAINT also drops
    primary, unique and check constraints). Running the migrations against
    a database would run the project's code, so their statements are
    replayed from sqlglot's parse instead."""
    keys, dropped, unmatched = [], 0, []
    for _, found, drops in sorted(files, key=lambda f: _natural(f[0])):
        events = [(k.line, 1, k) for k in found] + [(d.line, 0, d) for d in drops]
        for _, kind, item in sorted(events, key=lambda e: (e[0], e[1])):
            if kind:
                keys.append(item)
                continue
            if isinstance(item, TableRename):
                keys = [
                    replace(
                        k,
                        table=item.new_name if k.table == item.table else k.table,
                        references=item.new_name
                        if k.references == item.table
                        else k.references,
                    )
                    for k in keys
                ]
                continue
            if item.constraint is None:
                left = [k for k in keys if item.table not in (k.table, k.references)]
            else:
                left = [
                    k
                    for k in keys
                    if k.table != item.table
                    or item.constraint
                    not in (k.name, None if k.name else _postgres_key_name(k))
                ]
                if len(left) == len(keys):
                    unmatched.append(item)
            dropped += len(keys) - len(left)
            keys = left
    return keys, dropped, unmatched


def replay_tables(files):
    """The tables left once a migration set's files run in order, as
    ``replay_foreign_keys`` orders them: ``files`` holds (path, tables,
    changes). DROP TABLE removes a table; RENAME TO moves it, declared
    where it is renamed; ColumnChange adds, drops and renames its columns
    (a renamed column is declared where it is renamed). A table created
    twice keeps its first declaration.
    Returns (tables, dropped count, renamed count)."""
    state, dropped, renamed = {}, 0, 0
    for _, found, changes in sorted(files, key=lambda f: _natural(f[0])):
        events = [(t.line, 1, t) for t in found] + [(c.line, 0, c) for c in changes]
        for _, kind, item in sorted(events, key=lambda e: (e[0], e[1])):
            if kind:
                state.setdefault(item.name.lower(), item)
            elif isinstance(item, ColumnChange):
                table = state.get(item.table)
                if table is None:
                    continue
                names = [c[0] for c in table.columns]
                target = item.column
                if target not in names:
                    target = next(
                        (n for n in names if n.lower() == target.lower()), target
                    )
                columns = [c for c in table.columns if c[0] != target]
                if item.action == "add":
                    columns = [
                        *table.columns,
                        *(
                            ()
                            if len(columns) < len(table.columns)
                            else ((item.column, item.file, item.line),)
                        ),
                    ]
                elif item.action == "rename":
                    columns = [
                        (item.new_name, item.file, item.line) if c[0] == target else c
                        for c in table.columns
                    ]
                state[item.table] = replace(table, columns=tuple(columns))
            elif isinstance(item, TableRename):
                if item.table in state:
                    state[item.new_name] = replace(
                        state.pop(item.table),
                        file=item.file,
                        line=item.line,
                        name=item.new_name,
                    )
                    renamed += 1
            elif item.constraint is None and state.pop(item.table, None):
                dropped += 1
    return list(state.values()), dropped, renamed


def _sqlglot_ddl(text):
    """(line, name, schema, columns, complete) of each permanent table a
    statement creates, columns as (name, line), complete False when it takes
    columns from elsewhere; None when no dialect parses it."""
    import sqlglot
    from sqlglot import exp
    from sqlglot.errors import SqlglotError

    for dialect in DDL_DIALECTS:
        try:
            trees = [t for t in sqlglot.parse(text, read=dialect) if t is not None]
        except (SqlglotError, ValueError, RecursionError):
            continue
        if not trees or any(isinstance(t, exp.Command) for t in trees):
            continue  # A statement sqlglot only passes through as text.
        found = []
        for tree in trees:
            for create in tree.find_all(exp.Create):
                if (create.args.get("kind") or "").upper() != "TABLE":
                    continue
                properties = create.args.get("properties")
                if properties and any(
                    isinstance(p, exp.TemporaryProperty) for p in properties.expressions
                ):
                    continue
                table = create.this
                if isinstance(table, exp.Schema):
                    table = table.this
                if not isinstance(table, exp.Table) or not isinstance(
                    table.this, exp.Identifier
                ):
                    continue
                schema = create.this
                columns = (
                    tuple(
                        (
                            column_key(column),
                            column.this.meta.get("line", 1),
                        )
                        for column in schema.expressions
                        if isinstance(column, exp.ColumnDef)
                        and column.name
                        and not _table_clause_word(column)
                    )
                    if isinstance(schema, exp.Schema)
                    else ()
                )
                # Columns taken from elsewhere (AS SELECT, LIKE, INHERITS,
                # PARTITION OF) are not listed.
                complete = (
                    isinstance(schema, exp.Schema)
                    and create.expression is None
                    and not any(
                        isinstance(
                            node,
                            (
                                exp.LikeProperty,
                                exp.InheritsProperty,
                                exp.PartitionedOfProperty,
                            ),
                        )
                        for node in create.walk()
                    )
                )
                found.append(
                    (
                        table.this.meta.get("line", 1),
                        table.name.lower(),
                        table.db.lower() or None,
                        columns,
                        complete,
                    )
                )
        return found
    return None


def _token_ddl(statement):
    """(name, schema, line) of the table a CREATE TABLE statement no dialect
    parses names, read from sqlglot's tokens: CREATE, modifiers, TABLE, an
    optional IF NOT EXISTS, then a dotted name. None for a temporary table
    or another statement."""
    from sqlglot.tokens import TokenType

    words = iter(statement)
    if next(words).token_type != TokenType.CREATE:
        return None
    for token in words:
        if token.token_type == TokenType.TABLE:
            break
        if token.text.upper() in ("TEMP", "TEMPORARY"):
            return None
        if token.text.upper() not in ("OR", "REPLACE", "GLOBAL", "LOCAL", "UNLOGGED"):
            return None
    else:
        return None
    rest = list(words)
    if [t.text.upper() for t in rest[:3]] == ["IF", "NOT", "EXISTS"]:
        rest = rest[3:]
    parts = []
    for token in rest:
        if parts and len(parts) % 2 == 1:
            if token.token_type != TokenType.DOT:
                break
            parts.append(token)
        elif token.token_type in (TokenType.VAR, TokenType.IDENTIFIER):
            parts.append(token)
        else:
            break
    names = parts[::2]
    if not names:
        return None
    return (
        names[-1].text.lower(),
        names[-2].text.lower() if len(names) > 1 else None,
        names[-1].line,
    )


# Words that end a table reference list or cannot be a table or an alias.
_SQL_KEYWORDS = {
    "where",
    "join",
    "inner",
    "left",
    "right",
    "full",
    "outer",
    "cross",
    "natural",
    "on",
    "using",
    "group",
    "order",
    "having",
    "limit",
    "offset",
    "fetch",
    "union",
    "intersect",
    "except",
    "minus",
    "set",
    "values",
    "select",
    "from",
    "into",
    "as",
    "lateral",
    "only",
    "window",
    "for",
    "returning",
    "when",
    "then",
    "default",
    "output",
    "with",
    "start",
    "connect",
    "pivot",
    "unpivot",
    "tablesample",
    "qualify",
    "in",
    "and",
    "or",
    "not",
    "is",
    "by",
    "straight_join",
    "apply",
    "partition",
}
_TOKEN = re.compile(r'"[^"]*"|`[^`]*`|\[[^\]]*\]|[A-Za-z_\x00][\w$#\x00]*|[(),.;]|\S')


@dataclass(frozen=True)
class Statement:
    """Tables (or, in JPQL, entity names) one statement reads and writes."""

    reads: tuple[str, ...]
    writes: tuple[str, ...]
    # Who read it: "sqlglot"; "tokens" for SQL with text the code does not
    # fix, or JPQL, which no SQL parser reads; "tokens_not_parsed" for SQL
    # sqlglot rejects in every dialect.
    reader: str = "sqlglot"
    # The text sqlglot read and the dialect that read it, for its columns.
    text: str = _field(default="", compare=False, repr=False)
    dialect: str | None = _field(default=None, compare=False, repr=False)
    # For code that may run any of several statements (one per path), each.
    alternatives: tuple["Statement", ...] = _field(
        default=(), compare=False, repr=False
    )
    # The database system catalogs it reads (is_catalog), named with their
    # catalog schema (``catalog_name``): kept apart from ``reads``, which
    # holds the application's tables.
    catalogs: tuple[str, ...] = _field(default=(), compare=False, repr=False)
    # The tables a CREATE TABLE in it declares (``Ddl``, lines counted from
    # the statement's first): code that makes its own tables declares them,
    # a name after a prefix the code does not fix by the name.
    created: tuple = _field(default=(), compare=False, repr=False)
    # The foreign keys those CREATE TABLE statements (and ALTER TABLE ...
    # ADD FOREIGN KEY beside them) declare (``ForeignKey``, lines counted
    # from the statement's first).
    keys: tuple = _field(default=(), compare=False, repr=False)
    # The text as written, when a table name in it follows a prefix the
    # code does not fix: with the names resolved, sqlglot reads its columns.
    prefixed_text: str = _field(default="", compare=False, repr=False)

    def names_tables(self):
        """Whether it names any table: the application's (read, written
        or created) or a system catalog."""
        return bool(self.reads or self.writes or self.catalogs or self.created)


def _word(token):
    return token.lower() if token[:1].isalpha() or token[:1] == "_" else None


def _is_name(token):
    return token[:1] in '"`[' or (
        (token[:1].isalpha() or token[:1] in "_\x00")
        and token.lower() not in _SQL_KEYWORDS
    )


# Database system catalogs: their names are the database's, not the
# application's. Schemas: the SQL standard's information_schema, PostgreSQL's
# pg_catalog, SQL Server's and MySQL's sys, MySQL's performance_schema.
# PostgreSQL names its catalogs pg_* and SQLite reserves sqlite_* (both
# documented reserved prefixes); Oracle's data dictionary views are listed.
CATALOG_SCHEMAS = frozenset(
    {"information_schema", "pg_catalog", "sys", "performance_schema"}
)
ORACLE_DICTIONARY = frozenset(
    f"{scope}_{view}"
    for scope in ("all", "user", "dba")
    for view in (
        "users",
        "tables",
        "tab_columns",
        "tab_cols",
        "tab_identity_cols",
        "json_columns",
        "mviews",
        "tab_comments",
        "col_comments",
        "constraints",
        "cons_columns",
        "indexes",
        "ind_columns",
        "views",
        "sequences",
        "objects",
        "synonyms",
        "triggers",
    )
)


def is_catalog(parts):
    """Whether a (lower case, possibly schema-qualified) name is a database
    system catalog."""
    if len(parts) > 1 and parts[-2] in CATALOG_SCHEMAS:
        return True
    name = parts[-1]
    return name.startswith(("pg_", "sqlite_")) or (
        len(parts) == 1 and name in ORACLE_DICTIONARY
    )


def catalog_name(parts):
    """The name of the system catalog ``parts`` names (lower case,
    possibly schema-qualified), with its catalog schema: ``pg_catalog.``
    for PostgreSQL's ``pg_*`` written without one (pg_catalog is always on
    PostgreSQL's search path), else as written."""
    if len(parts) > 1 and parts[-2] in CATALOG_SCHEMAS:
        return f"{parts[-2]}.{parts[-1]}"
    if parts[-1].startswith("pg_"):
        return f"pg_catalog.{parts[-1]}"
    return ".".join(parts[-2:])


# Dialects sqlglot tries, in order; the first that parses the text reads it.
SQL_DIALECTS = ("postgres", "mysql", "sqlite", "tsql", "oracle", None)


_CREATE_TABLE = re.compile(
    r"\bcreate\s+(?:(?:global|local|temp|temporary|unlogged)\s+)*table\b"
    r"(?:\s+if\s+not\s+exists)?",
    re.IGNORECASE,
)
def _runs_sql(words: list, text: str) -> bool:
    """Whether a text the code runs is a statement the graph reads: one
    that reads or writes tables, or a CREATE TABLE the code runs itself
    (tables an app sets up at start-up rather than in migrations)."""
    if not words:
        return False
    verb = words[0].lower()
    return verb in SQL_VERBS or (verb == "create" and bool(_CREATE_TABLE.search(text)))


# Unknown text right before a name (a configured prefix).
_NAME_PREFIX = re.compile(r"\x00(?=[A-Za-z_])")


def _created_tables(text):
    """The permanent tables a CREATE TABLE in SQL text code runs declares,
    a name after a prefix the code does not fix declared by that name."""
    if not _CREATE_TABLE.search(text):
        return ()
    return tuple(extract_ddl("", _NAME_PREFIX.sub("", text).encode()) or ())


def unprefixed(text):
    """SQL text with the unknown prefixes of names dropped, for sqlglot to
    read the statement's columns against the declared tables."""
    return _NAME_PREFIX.sub("", text)


def statement_tables(text, jpql=False):
    """The tables a SQL statement reads and writes, from sqlglot.

    SQL that holds text the code does not fix (PLACEHOLDER), which no
    parser accepts, and JPQL, which is not SQL, are read by the token
    reader (``_token_statement_tables``). Other SQL is parsed by sqlglot in
    the first of SQL_DIALECTS that accepts it; SQL no dialect accepts is
    read by the token reader with ``reader="tokens_not_parsed"``.

    INSERT/REPLACE/MERGE targets, UPDATE and DELETE targets (an alias in a
    multi-table DELETE resolved to its table) and TRUNCATE are written;
    every other table is read. Common table expression names and ``dual``
    are left out; system catalogs (is_catalog) are listed apart, in
    ``catalogs``; ``schema.table`` gives ``table``."""
    created = () if jpql else _created_tables(text)
    if created:
        # A CREATE TABLE declares its table; it does not read it.
        names = {d.name for d in created}
        found = statement_tables(_CREATE_TABLE.sub(" ", text), jpql)
        return replace(
            found,
            reads=tuple(
                n
                for n in found.reads
                if n not in names and n.lstrip("\x00") not in names
            ),
            created=created,
            keys=tuple(
                (extract_foreign_keys("", text.encode()) or ((),))[0]
                if PLACEHOLDER not in text
                else ()
            ),
        )
    if jpql or PLACEHOLDER in text:
        found = replace(_token_statement_tables(text, jpql), reader="tokens")
        if any(n.startswith("\x00") for n in found.reads + found.writes):
            found = replace(found, prefixed_text=text)
        return found
    # JDBC and JPA positional parameters (?1), which no dialect reads, are
    # bind markers like ``?``.
    masked = _COMMENT_OR_STRING.sub(_blank, text)
    # So are named parameters: sqlc's @name, SQL Server's @p, MySQL's @var
    # (never a table or column; PostgreSQL would read @ as its absolute
    # value operator). @@ system variables stay.
    for match in reversed(list(re.finditer(r"(?<![@\w])@[A-Za-z_]\w*", masked))):
        text = (
            text[: match.start()]
            + "?"
            + " " * (len(match.group()) - 1)
            + text[match.end() :]
        )
    masked = _COMMENT_OR_STRING.sub(_blank, text)
    for match in reversed(list(re.finditer(r"\?\d+", masked))):
        text = (
            text[: match.start()]
            + "?"
            + " " * (len(match.group()) - 1)
            + text[match.end() :]
        )
    found = _sqlglot_tables(text)
    if found is None:
        # Syntax sqlglot does not know yet (PostgreSQL 18's RETURNING WITH
        # (OLD AS o), SQLite's VARYING CHARACTER): read by the token
        # reader and counted as such.
        return replace(_token_statement_tables(text), reader="tokens_not_parsed")
    reads, writes, dialect, catalogs = found
    return Statement(reads, writes, text=text, dialect=dialect, catalogs=catalogs)


def _sqlglot_tables(text):
    """(reads, writes, dialect, system catalogs read) of SQL text by
    sqlglot, or None."""
    # sqlglot is a required dependency, imported when SQL is first read so
    # that importing the package stays free of it (a core-only install).
    import sqlglot
    from sqlglot import exp
    from sqlglot.errors import SqlglotError

    for dialect in SQL_DIALECTS:
        try:
            trees = [t for t in sqlglot.parse(text, read=dialect) if t is not None]
        except (SqlglotError, ValueError, RecursionError):
            continue
        if not trees or any(isinstance(t, exp.Command) for t in trees):
            continue  # A statement sqlglot only passes through as text.
        reads, writes, catalogs = [], [], []
        for tree in trees:
            aliases = {
                table_key(t.alias): t
                for t in tree.find_all(exp.Table)
                if t.alias and t.name
            }
            written = set()
            for node in tree.walk():
                targets = []
                if isinstance(node, (exp.Insert, exp.Update, exp.Merge)):
                    targets = [node.this]
                elif isinstance(node, exp.Delete):
                    targets = [node.this, *(node.args.get("tables") or ())]
                elif isinstance(node, exp.TruncateTable):
                    targets = list(node.expressions)
                for target in targets:
                    if isinstance(target, exp.Schema):
                        target = target.this
                    if not isinstance(target, exp.Table) or not target.name:
                        continue
                    written.add(id(target))
                    if not target.db and table_key(target.name) in aliases:
                        target = aliases[table_key(target.name)]
                        written.add(id(target))
                    name = _sqlglot_name(target)
                    if name is not None:
                        writes.append(name)
            for table in tree.find_all(exp.Table):
                if id(table) in written or table.find_ancestor(exp.Lock):
                    continue  # FOR UPDATE OF t names a table already read.
                name = _sqlglot_name(table)
                if name is not None:
                    reads.append(name)
                elif (catalog := _sqlglot_catalog(table)) is not None:
                    catalogs.append(catalog)
        return (
            tuple(dict.fromkeys(reads)),
            tuple(dict.fromkeys(writes)),
            dialect,
            tuple(dict.fromkeys(catalogs)),
        )
    return None


@dataclass(frozen=True)
class ColumnUse:
    """A column a statement reads (names in a read position) or writes
    (assigns, inserts or sets on conflict). ``filters`` marks a read that
    picks rows by a value the statement is given: the column compared, in
    a WHERE, HAVING or join condition, with something that names no column
    (a placeholder, a literal), as in ``WHERE owner_id = $1``."""

    table: str  # table key
    column: str
    writes: bool
    filters: bool = False


def statement_columns(statement, schema):
    """(uses, complete tables) of a statement sqlglot read: the ColumnUse of
    each column it names, resolved by sqlglot's optimizer (qualify) against
    ``schema`` ({table key: column names}, the tables whose columns are all
    known), and the tables of the statement every column reference of which
    resolved to one of their columns (a ``*`` expands to all of them). A
    reference that names no column of a known table, or that sqlglot cannot
    attribute to one table, leaves the tables it could belong to incomplete.
    None for a statement sqlglot did not read."""
    import sqlglot
    from sqlglot.errors import SqlglotError

    if statement is not None and statement.alternatives:
        # Code that may run any of them uses every one's columns; a table
        # is complete when it is in each one that names it.
        found = [statement_columns(s, schema) for s in statement.alternatives]
        if any(f is None for f in found):
            return None
        uses = _merged(u for f in found for u in f[0])
        named = [{*s.reads, *s.writes} & set(schema) for s in statement.alternatives]
        complete = frozenset(
            t
            for t in set().union(*named)
            if all(t in f[1] for f, n in zip(found, named) if t in n)
        )
        return uses, complete
    if statement is None or statement.reader != "sqlglot" or not statement.text:
        return None
    try:
        trees = [
            t
            for t in sqlglot.parse(statement.text, read=statement.dialect)
            if t is not None
        ]
    except (SqlglotError, ValueError, RecursionError):
        return None
    state = _Columns(schema, statement.dialect)
    for tree in trees:
        state.statement(tree)
    complete = frozenset(t for t in state.seen - state.unresolved if t in schema)
    return _merged(state.uses), complete


def _merged(uses):
    """One ColumnUse a column and kind of use, in order: a read filters
    when any of the statement's reads of the column does."""
    filters = {}
    for u in uses:
        key = (u.table, u.column, u.writes)
        filters[key] = filters.get(key, False) or u.filters
    return tuple(ColumnUse(*key, f) for key, f in filters.items())


def statement_row(statement, schema):
    """The row a statement returns, in order: for each output of its
    outermost SELECT (or RETURNING list), (name, column), the name the row
    gives it (its alias, else the column's name) and the (table key,
    column) it passes on unchanged, through aliases and derived tables, or
    None for a computed value. ``schema`` is as statement_columns', so
    a ``*`` expands to the known columns. None for a statement sqlglot did
    not read, that returns no row, or whose paths (``alternatives``)
    return different rows."""
    import sqlglot
    from sqlglot import exp
    from sqlglot.errors import SqlglotError
    from sqlglot.optimizer.qualify import qualify
    from sqlglot.optimizer.scope import build_scope
    from sqlglot.schema import MappingSchema

    if statement is not None and statement.alternatives:
        found = {statement_row(s, schema) for s in statement.alternatives}
        return found.pop() if len(found) == 1 else None
    if statement is None or statement.reader != "sqlglot" or not statement.text:
        return None
    try:
        trees = [
            t
            for t in sqlglot.parse(statement.text, read=statement.dialect)
            if t is not None
        ]
        if len(trees) != 1:
            return None
        mapping = MappingSchema(
            {t: {c: "UNKNOWN" for c in columns} for t, columns in schema.items()},
            dialect=statement.dialect,
            normalize=False,
        )
        tree = qualify(
            trees[0].copy(),
            schema=mapping,
            dialect=statement.dialect,
            validate_qualify_columns=False,
            quote_identifiers=False,
            identify=False,
        )
    except (SqlglotError, ValueError, KeyError, RecursionError):
        return None

    def key(table):
        return table_key(table.name) if table.name else None

    if isinstance(tree, (exp.Insert, exp.Update, exp.Delete)):
        returning = tree.args.get("returning")
        target = tree.this.this if isinstance(tree.this, exp.Schema) else tree.this
        if returning is None or not isinstance(target, exp.Table):
            return None
        names = {target.name, target.alias_or_name}
        outputs = []
        for item in returning.expressions:
            name = item.alias_or_name
            item = item.unalias()
            if isinstance(item, exp.Star):
                outputs += [(c, (key(target), c)) for c in schema.get(key(target), ())]
            elif isinstance(item, exp.Column) and (
                not item.table or item.table in names
            ):
                outputs.append((name, (key(target), column_key(item))))
            else:
                outputs.append((name, None))
        if any(column is not None and not column[1] for _, column in outputs):
            return None
        return tuple(outputs)
    if not isinstance(tree, exp.Select):
        return None
    try:
        scope = build_scope(tree)
    except (SqlglotError, ValueError, KeyError, RecursionError):
        return None
    if scope is None:
        return None

    def output(scope, item):
        item = item.unalias()
        if not isinstance(item, exp.Column) or not item.table:
            return None
        source = scope.sources.get(item.table)
        if isinstance(source, exp.Table):
            table = key(source)
            return (table, column_key(item)) if table in schema else None
        inner = getattr(source, "expression", None)
        if not isinstance(inner, exp.Select):
            return None
        named = [p for p in inner.expressions if p.alias_or_name == item.name]
        return output(source, named[0]) if len(named) == 1 else None

    if any(isinstance(p.unalias(), exp.Star) for p in tree.expressions):
        return None  # a * qualify could not expand: a table's columns unknown
    return tuple((p.alias_or_name, output(scope, p)) for p in tree.expressions)


def statement_outputs(statement, schema):
    """The columns of the row a statement returns, in order (statement_row
    without the names): None where an output is a computed value; None
    for a statement whose row is not known."""
    row = statement_row(statement, schema)
    return None if row is None else tuple(column for _, column in row)


class _Columns:
    """Column uses of statements, gathered by statement_columns."""

    def __init__(self, schema, dialect):
        from sqlglot.schema import MappingSchema

        self.schema = schema
        self.dialect = dialect
        # Names are compared as the engine keeps them (column_key), so the
        # schema is not normalized again.
        self.mapping = MappingSchema(
            {t: {c: "UNKNOWN" for c in columns} for t, columns in schema.items()},
            dialect=dialect,
            normalize=False,
        )
        self.uses, self.seen, self.unresolved = [], set(), set()

    def _key(self, table):
        return table_key(table.name) if table.name else None

    def _use(self, table, column, writes, filters=False):
        """Record a column of ``table`` (a key), or mark it unresolved."""
        self.seen.add(table)
        if column in self.schema.get(table, ()):
            self.uses.append(ColumnUse(table, column, writes, filters))
        else:
            self.unresolved.add(table)

    @staticmethod
    def _filters(column):
        """Whether ``column`` is compared, in a condition picking rows,
        with a value that names no column."""
        from sqlglot import exp

        side, node = column, column.parent
        while node is not None:
            if isinstance(
                node,
                (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE, exp.Is, exp.In),
            ):
                others = [
                    x
                    for v in node.args.values()
                    if v is not None and v is not side
                    for x in (v if isinstance(v, list) else [v])
                ]
                if not others or any(
                    isinstance(x, exp.Expression)
                    and (isinstance(x, exp.Column) or x.find(exp.Column))
                    for x in others
                ):
                    return False
                within = node.parent
                while isinstance(within, (exp.And, exp.Or, exp.Paren, exp.Not)):
                    within = within.parent
                return isinstance(within, (exp.Where, exp.Having, exp.Join))
            if isinstance(node, (exp.Paren, exp.Cast, exp.Func)) and not isinstance(
                node, (exp.Subquery, exp.Select)
            ):
                side, node = node, node.parent
                continue
            return False
        return False

    def _all_tables(self, tree):
        from sqlglot import exp

        found = {self._key(t) for t in tree.find_all(exp.Table)} - {None}
        self.seen |= found
        self.unresolved |= found

    def select(self, tree):
        """Columns a query reads, by sqlglot's scopes after qualify."""
        from sqlglot import exp
        from sqlglot.errors import SqlglotError
        from sqlglot.optimizer.qualify import qualify
        from sqlglot.optimizer.scope import traverse_scope

        try:
            qualified = qualify(
                tree.copy(),
                schema=self.mapping,
                dialect=self.dialect,
                validate_qualify_columns=False,
                quote_identifiers=False,
                identify=False,
            )
            scopes = traverse_scope(qualified)
        except (SqlglotError, ValueError, KeyError, RecursionError):
            self._all_tables(tree)
            return
        for scope in scopes:
            tables = {
                alias: self._key(source)
                for alias, source in scope.sources.items()
                if isinstance(source, exp.Table) and self._key(source)
            }
            self.seen |= set(tables.values())
            projections = (
                scope.expression.expressions
                if isinstance(scope.expression, exp.Select)
                else ()
            )
            if any(
                isinstance(p, exp.Star)
                or (isinstance(p, exp.Column) and isinstance(p.this, exp.Star))
                for p in projections
            ):
                # A * qualify could not expand: a table's columns unknown.
                self.unresolved |= set(tables.values())
            for column in scope.columns:
                if isinstance(column.this, exp.Star):
                    continue
                source = scope.sources.get(column.table) if column.table else None
                if source is None:
                    if column.table or len(tables) != 1:
                        # Not attributed to one source (an output alias is
                        # resolved by qualify, not left here).
                        if not self._is_output_alias(scope, column):
                            self.unresolved |= set(tables.values())
                        continue
                    table = next(iter(tables.values()))
                    self._use(table, column.name, False, self._filters(column))
                elif isinstance(source, exp.Table):
                    table = self._key(source)
                    if table is not None:
                        self._use(table, column.name, False, self._filters(column))

    @staticmethod
    def _is_output_alias(scope, column):
        from sqlglot import exp

        if column.table or not isinstance(scope.expression, exp.Select):
            return False
        return column.name in {p.alias for p in scope.expression.expressions if p.alias}

    def _query(self, target, extra_sources, expressions, where, with_):
        """Columns read by ``expressions`` and ``where`` over ``target`` and
        ``extra_sources``, as the SELECT that reads them."""
        from sqlglot import exp

        select = exp.Select(
            expressions=[e.copy() for e in expressions] or [exp.Literal.number(1)]
        ).from_(target.copy())
        for source in extra_sources:
            select = select.join(source.copy())
        if where is not None:
            select.set("where", where.copy())
        if with_ is not None:
            select.set("with_", with_.copy())
        self.select(select)

    def _target(self, node):
        from sqlglot import exp

        target = node.this
        if isinstance(target, exp.Schema):
            target = target.this
        return target if isinstance(target, exp.Table) else None

    def _assigned(self, target, key, assignments, writes=True):
        """Columns that SET-style ``a = b`` pairs assign on ``target``."""
        from sqlglot import exp

        names = {target.name, target.alias_or_name}
        values = []
        for pair in assignments:
            if not isinstance(pair, exp.EQ):
                continue
            left = pair.this
            if isinstance(left, exp.Column) and (not left.table or left.table in names):
                self._use(key, column_key(left), writes)
            else:
                self.unresolved.add(key)
            values.append(pair.expression)
        return values

    def statement(self, tree):
        from sqlglot import exp

        dml = (exp.Update, exp.Insert, exp.Delete)
        if any(isinstance(c.this, dml) for c in tree.find_all(exp.CTE)):
            # A data-modifying CTE is a statement of its own; the query
            # around it reads what it RETURNs, from its target.
            tree = tree.copy()
            for cte in list(tree.find_all(exp.CTE)):
                if not isinstance(cte.this, dml):
                    continue
                inner = cte.this
                self.statement(inner)
                target = self._target(inner)
                returning = inner.args.get("returning")
                stand_in = exp.Select(
                    expressions=[e.copy() for e in returning.expressions]
                    if returning
                    else [exp.Literal.number(1)]
                )
                if target is not None:
                    stand_in = stand_in.from_(target.copy())
                cte.set("this", stand_in)
        if isinstance(tree, (exp.Select, exp.SetOperation)):
            self.select(tree)
            return
        with_ = tree.args.get("with_")
        returning = tree.args.get("returning")
        returned = list(returning.expressions) if returning else []
        if isinstance(tree, exp.Update):
            target = self._target(tree)
            key = target and self._key(target)
            if key is None:
                self._all_tables(tree)
                return
            values = self._assigned(target, key, tree.expressions)
            sources = []
            from_ = tree.args.get("from")
            if from_ is not None:
                sources.append(from_.this)
            sources.extend(j.this for j in tree.args.get("joins") or ())
            self._query(
                target, sources, values + returned, tree.args.get("where"), with_
            )
        elif isinstance(tree, exp.Delete):
            target = self._target(tree)
            key = target and self._key(target)
            if key is None:
                self._all_tables(tree)
                return
            self.seen.add(key)
            sources = list(tree.args.get("using") or ())
            self._query(target, sources, returned, tree.args.get("where"), with_)
        elif isinstance(tree, exp.Insert):
            target = self._target(tree)
            key = target and self._key(target)
            if key is None:
                self._all_tables(tree)
                return
            if isinstance(tree.this, exp.Schema) and tree.this.expressions:
                for column in tree.this.expressions:
                    self._use(key, column_key(column), True)
            elif key in self.schema:
                for column in self.schema[key]:
                    self._use(key, column, True)
            else:
                self.seen.add(key)
                self.unresolved.add(key)
            source = tree.expression
            if isinstance(source, (exp.Select, exp.SetOperation)):
                if with_ is not None and not source.args.get("with_"):
                    source = source.copy()
                    source.set("with_", with_.copy())
                self.select(source)
            conflict = tree.args.get("conflict")
            values = []
            if conflict is not None:
                for column in conflict.args.get("conflict_keys") or ():
                    self._use(key, column_key(column), False)
                values = self._assigned(target, key, conflict.expressions or ())
                # EXCLUDED.c is the row being inserted, not a read.
                values = [
                    v
                    for v in values
                    if not (isinstance(v, exp.Column) and v.table.lower() == "excluded")
                ]
            if values or returned:
                self._query(target, [], values + returned, None, None)
        else:
            self._all_tables(tree)


def _visible_ctes(table):
    """The names of the common table expressions a table reference can
    name: those of every enclosing WITH, except that inside the body of one
    of them only the earlier ones are visible (and itself, under
    RECURSIVE). sqlglot's scope builder does not build scopes for
    data-modifying CTEs (``WITH t AS (UPDATE t ... RETURNING *)``), so the
    SQL visibility rule is applied here."""
    from sqlglot import exp

    names, node = set(), table
    while node is not None:
        parent = node.parent
        if isinstance(parent, exp.With):
            # ``node`` is one CTE of this WITH: the earlier ones are visible.
            ctes = list(parent.expressions)
            index = next((i for i, c in enumerate(ctes) if c is node), len(ctes))
            if parent.args.get("recursive"):
                index += 1
            names |= {table_key(c.alias_or_name) for c in ctes[:index]}
        elif parent is not None:
            # The WITH of an enclosing statement (arg "with_" in sqlglot 30,
            # "with" before).
            clause = next(
                (
                    v
                    for k, v in parent.args.items()
                    if k in ("with", "with_") and isinstance(v, exp.With)
                ),
                None,
            )
            if clause is not None and clause is not node:
                names |= {table_key(c.alias_or_name) for c in clause.expressions}
        node = parent
    return names


def _sqlglot_name(table, ctes=None):
    """The table key of a sqlglot Table, or None for a CTE it can name,
    ``dual``, a catalog or a table-valued function."""
    from sqlglot import exp

    if not table.name or not isinstance(table.this, exp.Identifier):
        return None
    parts = [table_key(p) for p in (table.catalog, table.db, table.name) if p]
    if len(parts) == 1 and parts[0] in _visible_ctes(table):
        return None
    if parts[-1] == "dual" or is_catalog(parts):
        return None
    return parts[-1]


def _sqlglot_catalog(table):
    """``catalog_name`` of a sqlglot Table that names a system catalog,
    else None."""
    from sqlglot import exp

    if not table.name or not isinstance(table.this, exp.Identifier):
        return None
    parts = [table_key(p) for p in (table.catalog, table.db, table.name) if p]
    return catalog_name(parts) if is_catalog(parts) else None


def _token_statement_tables(text, jpql=False):
    """The tables a SQL statement (or entities a JPQL one) names after FROM,
    JOIN, USING, INTO, UPDATE and TRUNCATE.

    INSERT/MERGE/REPLACE INTO, UPDATE, DELETE FROM and TRUNCATE targets are
    written; every other table is read. Comments, string literals, common
    table expression names, subqueries' own parentheses, function calls in
    FROM (a name followed by ``(``) and FROM inside function arguments
    (``EXTRACT(YEAR FROM d)``) are skipped. A name holding text the code
    does not fix (PLACEHOLDER) is dropped, and so is a system catalog
    (``information_schema.tables``, ``pg_class``, ``sqlite_master``; see
    is_catalog). In SQL ``schema.table`` gives ``table``; in JPQL a dotted
    name is a path (``o.pets``), not an entity.
    """
    text = _COMMENT_OR_STRING.sub(_blank, text)
    tokens = _TOKEN.findall(text)
    words = [_word(t) for t in tokens]
    # Common table expressions: name [(columns)] AS (
    ctes = set()
    for i, word in enumerate(words):
        if word == "as" and i + 1 < len(tokens) and tokens[i + 1] == "(" and i:
            j = i - 1
            if tokens[j] == ")":
                depth = 0
                while j >= 0:
                    depth += {")": 1, "(": -1}.get(tokens[j], 0)
                    if depth == 0:
                        break
                    j -= 1
                j -= 1
            if j >= 0 and _is_name(tokens[j]):
                ctes.add(table_key(tokens[j]))
    reads, writes, catalogs = [], [], []
    # Per parenthesis level: whether a statement verb opened it, so FROM is a
    # clause and not part of a function's arguments.
    levels = [False]
    i = 0

    def name_at(k, columns=False):
        """(name or None, next index) of a possibly dotted name at k; with
        ``columns`` a ``(`` after it opens a column list, not a call."""
        if k >= len(tokens) or not _is_name(tokens[k]):
            return None, k
        parts = [tokens[k]]
        k += 1
        while k + 1 < len(tokens) and tokens[k] == "." and _is_name(tokens[k + 1]):
            parts.append(tokens[k + 1])
            k += 2
        if k < len(tokens) and tokens[k] == "(" and not columns:
            return None, k  # A function call.
        if any("\x00" in p for p in parts[:-1]) or (
            "\x00" in parts[-1] and not _PREFIXED.match(parts[-1])
        ):
            return None, k
        if "\x00" in parts[-1]:
            # A literal name after text the code does not fix (a configured
            # table prefix): kept marked, for the tables the repository
            # declares to resolve (data-contracts' ``prefixed_links``).
            return "\x00" + table_key(parts[-1][1:]), k
        if jpql:
            return (parts[0] if len(parts) == 1 else None), k
        if is_catalog([table_key(p) for p in parts]):
            catalogs.append(catalog_name([table_key(p) for p in parts]))
            return None, k
        return table_key(parts[-1]), k

    def take(k, into, columns=False):
        name, k = name_at(k, columns)
        if name is not None and table_key(name) not in ctes and name != "dual":
            into.append(name)
        return k

    while i < len(tokens):
        token, word = tokens[i], words[i]
        previous = words[i - 1] if i else None
        if token == "(":
            levels.append(False)
        elif token == ")":
            if len(levels) > 1:
                levels.pop()
        elif word in ("select", "delete", "update", "insert", "merge", "with"):
            levels[-1] = True
        # JPQL may leave out SELECT: FROM Owner o WHERE ...
        if word == "from" and (levels[-1] or previous is None):
            target = writes if previous == "delete" else reads
            k = i + 1
            while k < len(tokens) and words[k] in ("only", "lateral"):
                k += 1
            k = take(k, target)
            # A comma-separated list: FROM a x, b AS y
            while True:
                while (
                    k < len(tokens)
                    and tokens[k] not in (",", "(", ")", ";")
                    and (
                        words[k] is None
                        or words[k] not in _SQL_KEYWORDS
                        or words[k] == "as"
                    )
                ):
                    k += 1
                if k < len(tokens) and tokens[k] == "," and levels[-1]:
                    k = take(k + 1, reads)
                    continue
                break
        elif word == "join":
            take(i + 1, reads)
        elif word == "using" and levels[-1]:
            take(i + 1, reads)
        elif word == "into" and previous in ("insert", "merge", "replace", "ignore"):
            take(i + 1, writes, columns=True)
        elif word == "update" and (previous is None or tokens[i - 1] in ";()"):
            take(i + 1, writes)
        elif word == "truncate":
            k = i + 1
            if k < len(tokens) and words[k] == "table":
                k += 1
            take(k, writes)
        i += 1
    return Statement(
        tuple(dict.fromkeys(reads)),
        tuple(dict.fromkeys(writes)),
        catalogs=tuple(dict.fromkeys(catalogs)),
    )


def default_table_name(entity):
    """Spring Boot's default physical name (Hibernate's
    CamelCaseToUnderscoresNamingStrategy): dots become underscores, an
    underscore goes before an upper-case letter that has a lower-case letter
    or digit on both sides, then lower case."""
    text = entity.replace(".", "_")

    def lower(ch):
        return ch.islower() or ch.isdigit()

    out = []
    for i, ch in enumerate(text):
        if (
            0 < i < len(text) - 1
            and lower(text[i - 1])
            and ch.isupper()
            and lower(text[i + 1])
        ):
            out.append("_")
        out.append(ch)
    return "".join(out).lower()


def _from(imports, written, packages):
    """Whether an annotation or type written in the file comes from ``packages``."""
    package, _, name = written.rpartition(".")
    if package:
        return any(package == p or package.startswith(p + ".") for p in packages)
    imported = imports.names.get(name, set())
    if imported:
        return any(i == p or i.startswith(p + ".") for i in imported for p in packages)
    return any(
        w == p or w.startswith(p + ".") for w in imports.wildcards for p in packages
    )


def _declarations(root):
    stack = [(root, ())]
    while stack:
        node, outer = stack.pop()
        if node.type in (
            "class_declaration",
            "interface_declaration",
            "record_declaration",
        ):
            yield node, outer
            name = node.child_by_field_name("name")
            outer = (*outer, name.text.decode("utf-8")) if name else outer
        stack.extend((c, outer) for c in reversed(node.named_children))


def extract_java(tree, content, file, definitions, constants=None):
    """(mappings, repositories) of one Java file."""
    root = tree.root_node
    imports = _Imports(root, content)
    values = _Values(root, content, constants, imports)
    package = _package(root, content)
    spans = {
        (d.line, d.column, d.end_line, d.end_column): d
        for d in _of_file(definitions, file)
    }
    mappings, repositories = [], []
    for node, outer in _declarations(root):
        name_node = node.child_by_field_name("name")
        definition = spans.get(
            (
                node.start_point.row + 1,
                node.start_point.column,
                node.end_point.row + 1,
                node.end_point.column,
            )
        )
        if name_node is None or definition is None:
            continue
        simple = _text(name_node, content)
        qualified = ".".join(p for p in (package, *outer, simple) if p)
        if node.type == "class_declaration":
            annotations = {
                w.rpartition(".")[2]: a
                for w, a in _annotations(node, content)
                if _from(imports, w, _PERSISTENCE)
            }
            if "Entity" not in annotations:
                continue
            explicit = None
            if "Table" in annotations:
                written = _arguments(annotations["Table"]).get("name")
                if written is not None:
                    explicit = values.evaluate(written)
                    if PLACEHOLDER in explicit or not explicit:
                        continue  # A name the file does not fix.
            entity = simple
            entity_name = _arguments(annotations["Entity"]).get("name")
            if entity_name is not None:
                entity = values.evaluate(entity_name)
                if PLACEHOLDER in entity or not entity:
                    entity = simple
            mappings.append(
                Mapping(
                    file,
                    definition.id,
                    qualified,
                    table_key(explicit) if explicit else default_table_name(entity),
                    explicit is not None,
                    node.start_point.row + 1,
                    node.start_point.column,
                    entity_name=entity,
                )
            )
            mappings.extend(
                _association_tables(
                    node, content, file, definition.id, qualified, imports, values
                )
            )
        elif node.type == "interface_declaration":
            extends = next(
                (c for c in node.named_children if c.type == "extends_interfaces"),
                None,
            )
            if extends is None:
                continue
            for written_type in _generic_types(extends):
                base = _type_name(written_type.named_children[0], content)
                short = base.rpartition(".")[2] if base else None
                if short not in READ_WRITE_REPOSITORIES | READ_ONLY_REPOSITORIES:
                    continue
                if not _from(imports, base, (_SPRING_DATA,)):
                    continue
                arguments = next(
                    (
                        c
                        for c in written_type.named_children
                        if c.type == "type_arguments"
                    ),
                    None,
                )
                first = arguments.named_children[0] if arguments else None
                written = _type_name(first, content)
                if not written:
                    continue
                repositories.append(
                    Repository(
                        file,
                        definition.id,
                        written,
                        _candidates(written, imports, package),
                        short in READ_WRITE_REPOSITORIES,
                        node.start_point.row + 1,
                        node.start_point.column,
                    )
                )
    return mappings, repositories


def _association_tables(entity, content, file, entity_id, qualified, imports, values):
    """Mappings for the @JoinTable and @CollectionTable names of an entity's
    fields and getters (not of nested classes)."""
    body = entity.child_by_field_name("body")
    found = []
    for member in body.named_children if body is not None else ():
        if member.type not in ("field_declaration", "method_declaration"):
            continue
        for written, annotation in _annotations(member, content):
            if written.rpartition(".")[2] not in (
                "JoinTable",
                "CollectionTable",
            ) or not _from(imports, written, _PERSISTENCE):
                continue
            name = _arguments(annotation).get("name")
            text = values.evaluate(name) if name is not None else PLACEHOLDER
            if PLACEHOLDER in text or not text:
                continue  # Default join table names are not derived.
            if member.type == "field_declaration":
                declarator = member.child_by_field_name("declarator")
                label = declarator.child_by_field_name("name") if declarator else None
            else:
                label = member.child_by_field_name("name")
            found.append(
                Mapping(
                    file,
                    entity_id,
                    qualified,
                    table_key(text),
                    True,
                    annotation.start_point.row + 1,
                    annotation.start_point.column,
                    _text(label, content) if label is not None else "?",
                )
            )
    return found


def _type_name(node, content):
    """A written class type without type arguments, or None."""
    if node is None or node.type not in ("type_identifier", "scoped_type_identifier"):
        return None
    return re.sub(r"\s+", "", _text(node, content))


def _generic_types(extends):
    stack = list(extends.named_children)
    while stack:
        node = stack.pop(0)
        if node.type == "generic_type":
            yield node
        elif node.type == "type_list":
            stack[:0] = node.named_children


def _candidates(written, imports, package):
    """The qualified class names a written type may denote, best first: as
    written when qualified, else the single-type import, else the same
    package, then each wildcard import."""
    head, _, name = written.partition(".")
    if "." in written and head[:1].islower():
        return (written,)
    imported = sorted(imports.names.get(head, ()))
    if imported:
        return tuple(f"{p}.{written}" for p in imported)
    own = f"{package}.{written}" if package else written
    return (own, *(f"{w}.{written}" for w in sorted(imports.wildcards)))


# EntityManager methods that write (persist, merge, remove) or read (find,
# getReference) an entity's table.
ENTITY_MANAGER_WRITES = {"persist", "merge", "remove"}
ENTITY_MANAGER_READS = {"find", "getReference"}
_JAVA_SCOPES = ("method_declaration", "constructor_declaration", "lambda_expression")


@dataclass(frozen=True)
class EntityUse:
    """An EntityManager call on an entity whose type the code declares."""

    file: str
    owner_id: str | None
    entity: str  # the type as written
    candidates: tuple[str, ...]
    writes: bool
    line: int
    column: int


def _declared_types(scope, content):
    """{name: written type} of the parameters and locals declared once in a
    method, constructor or lambda (nested lambdas excluded)."""
    found = {}
    stack = [scope]
    while stack:
        node = stack.pop()
        if node.type in ("formal_parameter", "local_variable_declaration"):
            written = _type_name(node.child_by_field_name("type"), content)
            names = (
                [node.child_by_field_name("name")]
                if node.type == "formal_parameter"
                else [
                    d.child_by_field_name("name")
                    for d in node.children_by_field_name("declarator")
                ]
            )
            for name in names:
                if name is not None:
                    found.setdefault(_text(name, content), []).append(written)
        if node is not scope and node.type in _JAVA_SCOPES:
            continue
        stack.extend(node.named_children)
    # A name declared twice is known to be local but of no single type.
    return {n: t[0] if len(t) == 1 else None for n, t in found.items()}


def _field_types(body, content):
    """{name: written type} of the fields a class body declares once."""
    found = {}
    for node in body.named_children if body is not None else ():
        if node.type != "field_declaration":
            continue
        written = _type_name(node.child_by_field_name("type"), content)
        for declarator in node.children_by_field_name("declarator"):
            name = _text(declarator.child_by_field_name("name"), content)
            found.setdefault(name, []).append(written)
    return {n: t[0] for n, t in found.items() if len(t) == 1 and t[0]}


def _variable_type(node, scope, body, content):
    """The declared type of ``name`` (a parameter or local of the scope, else
    a field) or ``this.name`` (a field), or None."""
    if node is None:
        return None
    if node.type == "identifier":
        variable = _text(node, content)
        local = _declared_types(scope, content) if scope is not None else {}
        if variable in local:
            return local[variable]
        return _field_types(body, content).get(variable)
    if (
        node.type == "field_access"
        and _text(node.child_by_field_name("object"), content) == "this"
    ):
        return _field_types(body, content).get(
            _text(node.child_by_field_name("field"), content)
        )
    return None


def extract_entity_manager(tree, content, file, definitions):
    """EntityManager ``persist``/``merge``/``remove`` (WRITES) of a parameter,
    local or field whose declared type is a class, and ``find``/
    ``getReference`` (READS) of a class literal, in a file importing
    jakarta.persistence or javax.persistence."""
    root = tree.root_node
    imports = _Imports(root, content)
    if not any(_imports_package(imports, p) for p in _PERSISTENCE):
        return []
    package = _package(root, content)
    found = []
    # (node, enclosing scope, enclosing class body)
    stack = [(root, None, None)]
    while stack:
        node, scope, body = stack.pop()
        if node.type in _JAVA_SCOPES:
            scope = node
        elif node.type in (
            "class_declaration",
            "enum_declaration",
            "record_declaration",
        ):
            body = node.child_by_field_name("body")
        stack.extend((c, scope, body) for c in reversed(node.named_children))
        if node.type != "method_invocation":
            continue
        name = _text(node.child_by_field_name("name"), content)
        if name not in ENTITY_MANAGER_WRITES | ENTITY_MANAGER_READS:
            continue
        first = _first_argument(node)
        if first is None or _variable_type(
            node.child_by_field_name("object"), scope, body, content
        ) not in ("EntityManager", *(f"{p}.EntityManager" for p in _PERSISTENCE)):
            continue
        written = None
        if name in ENTITY_MANAGER_READS:
            if first.type == "class_literal":
                written = _type_name(first.named_children[0], content)
        else:
            written = _variable_type(first, scope, body, content)
        if not written:
            continue
        found.append(
            EntityUse(
                file,
                _innermost(definitions, file, node),
                written,
                _candidates(written, imports, package),
                name in ENTITY_MANAGER_WRITES,
                node.start_point.row + 1,
                node.start_point.column,
            )
        )
    return found


# Django ---------------------------------------------------------------------

_SPRING_JDBC = "org.springframework.jdbc"
# JdbcTemplate / NamedParameterJdbcTemplate / JdbcOperations methods whose
# first argument is SQL text.
JDBC_METHODS = {
    "query",
    "queryForObject",
    "queryForList",
    "queryForMap",
    "queryForRowSet",
    "queryForStream",
    "queryForInt",
    "queryForLong",
    "update",
    "batchUpdate",
    "execute",
}


@dataclass(frozen=True)
class SqlUse:
    """SQL (or JPQL) text that code runs, and the tables it names."""

    file: str
    owner_id: str | None  # the innermost declaration holding it
    how: str  # spring-data-query | jpa-query | jdbc-sql | jdbc-insert-table | mybatis-annotation
    jpql: bool
    statement: Statement | None  # None: text the file does not fix
    line: int
    column: int


def _imports_package(imports, prefix):
    return any(
        p == prefix or p.startswith(prefix + ".")
        for packages in (*imports.names.values(), imports.wildcards)
        for p in packages
    )


def _first_argument(call):
    arguments = call.child_by_field_name("arguments")
    named = [
        c
        for c in (arguments.named_children if arguments is not None else ())
        if c.type not in ("line_comment", "block_comment")
    ]
    return named[0] if named else None


def extract_java_sql(tree, content, file, definitions, constants=None):
    """SQL and JPQL that one Java file runs: Spring Data ``@Query`` methods,
    ``EntityManager.createQuery``/``createNativeQuery``, JdbcTemplate and
    JdbcClient SQL, and ``SimpleJdbcInsert.withTableName``."""
    root = tree.root_node
    imports = _Imports(root, content)
    persistence = any(_imports_package(imports, p) for p in _PERSISTENCE)
    jdbc = _imports_package(imports, _SPRING_JDBC)
    mybatis = _imports_package(imports, _MYBATIS)
    if not (persistence or jdbc or mybatis or _imports_package(imports, _SPRING_DATA)):
        return []
    values = _Values(root, content, constants, imports)
    found = []

    def use(node, how, jpql, text):
        statement = (
            None
            if text is None or text.replace(PLACEHOLDER, "").strip() == ""
            else statement_tables(text, jpql=jpql)
        )
        if statement and not statement.names_tables():
            if PLACEHOLDER in text:
                statement = None  # Its tables are in text the file does not fix.
        found.append(
            SqlUse(
                file,
                _innermost(definitions, file, node),
                how,
                jpql,
                statement,
                node.start_point.row + 1,
                node.start_point.column,
            )
        )

    stack = [root]
    while stack:
        node = stack.pop()
        stack.extend(reversed(node.named_children))
        if node.type == "method_declaration":
            for written, annotation in _annotations(node, content):
                kind = written.rpartition(".")[2]
                if (
                    mybatis
                    and kind in ("Select", "Insert", "Update", "Delete")
                    and _from(imports, written, (_MYBATIS,))
                ):
                    # MyBatis joins the strings of an array with spaces.
                    strings = values.strings(_arguments(annotation).get("value"))
                    text = (
                        None
                        if not strings
                        else mybatis_script(
                            PLACEHOLDER if PLACEHOLDER in strings else " ".join(strings)
                        )
                    )
                    use(node, "mybatis-annotation", False, text)
                    continue
                if kind != "Query" or not _from(imports, written, (_SPRING_DATA,)):
                    continue
                arguments = _arguments(annotation)
                value = arguments.get("value")
                native = arguments.get("nativeQuery")
                use(
                    node,
                    "spring-data-query",
                    not (native is not None and _text(native, content) == "true"),
                    None if value is None else values.evaluate(value),
                )
        elif node.type == "method_invocation":
            name = _text(node.child_by_field_name("name"), content)
            receiver = node.child_by_field_name("object")
            first = _first_argument(node)
            if first is None:
                continue
            if persistence and name in ("createQuery", "createNativeQuery"):
                text = values.evaluate(first)
                if first.type in ("string_literal", "binary_expression") or (
                    text != PLACEHOLDER
                ):
                    use(node, "jpa-query", name == "createQuery", text)
            elif jdbc and name == "sql":
                use(node, "jdbc-sql", False, values.evaluate(first))
            elif jdbc and name == "withTableName":
                text = values.evaluate(first)
                statement = (
                    None
                    if PLACEHOLDER in text or not text
                    else Statement((), (table_key(text.rpartition(".")[2]),))
                )
                found.append(
                    SqlUse(
                        file,
                        _innermost(definitions, file, node),
                        "jdbc-insert-table",
                        False,
                        statement,
                        node.start_point.row + 1,
                        node.start_point.column,
                    )
                )
            elif (
                jdbc
                and name in JDBC_METHODS
                and receiver is not None
                and receiver.type != "method_invocation"
            ):
                # Fluent JdbcClient calls (.sql(...).query(mapper)) are read
                # at .sql(); a JdbcTemplate is a field or local.
                text = values.evaluate(first)
                if first.type in ("string_literal", "binary_expression") or (
                    text != PLACEHOLDER
                ):
                    use(node, "jdbc-sql", False, text)
    return found


DJANGO_READS = {
    "aggregate",
    "all",
    "annotate",
    "count",
    "earliest",
    "exclude",
    "exists",
    "filter",
    "first",
    "get",
    "in_bulk",
    "iterator",
    "last",
    "latest",
    "values",
    "values_list",
    # Methods that start a chain as often as they continue one.
    "order_by",
    "only",
    "defer",
    "select_related",
    "prefetch_related",
    "distinct",
    "reverse",
    "select_for_update",
    "dates",
    "datetimes",
}
DJANGO_WRITES = {
    "bulk_create",
    "bulk_update",
    "create",
    "delete",
    "update",
}
DJANGO_READ_WRITES = {"get_or_create", "update_or_create"}


@dataclass(frozen=True)
class DjangoModel:
    file: str
    model_id: str
    name: str
    bases: tuple[str, ...]  # written base names, last dotted part
    django_base: bool  # one base is django.db.models.Model
    abstract: bool
    proxy: bool
    db_table: str | None
    app_label: str | None  # Meta.app_label
    m2m: tuple[tuple[str, str | None, bool], ...]  # (field, db_table, through)
    line: int
    column: int
    fields: tuple = ()  # DjangoField, in class order
    # (line, column) of each written base's last name, where an index
    # resolves it.
    base_at: tuple = ()


# Django's relation fields: those holding a foreign key column, and those
# whose column is on another table (or a join table).
DJANGO_FOREIGN_KEYS = frozenset({"ForeignKey", "OneToOneField"})
DJANGO_NO_COLUMN = frozenset(
    {"ManyToManyField", "GenericForeignKey", "GenericRelation", "ForeignObject"}
)


@dataclass(frozen=True)
class DjangoField:
    """A field assigned in a Django model class body: ``kind`` is the Django
    field class (django.db.models or django.contrib), or ``Field`` for a
    project's own field class; ``target`` the related model's written name
    (last dotted part, ``self`` for the model itself) for a relation."""

    name: str
    kind: str
    db_column: str | None
    target: str | None
    primary: bool
    line: int
    column: int
    related_query: str | None = None  # related_query_name, else related_name


@dataclass(frozen=True)
class DjangoAccess:
    file: str
    caller_id: str | None
    model: str  # the class name before .objects
    reads: bool
    writes: bool
    line: int
    column: int


def _string(node, content):
    """A plain string literal's text, or None."""
    if node is None or node.type != "string":
        return None
    parts = [c for c in node.named_children if c.type == "string_content"]
    if any(c.type == "interpolation" for c in node.named_children):
        return None
    prefix = _text(node, content).split("'")[0].split('"')[0].lower()
    if "f" in prefix or "b" in prefix:
        return None
    return "".join(_text(c, content) for c in parts)


def _python_imports(root, content):
    """{local name: dotted origin} of a module's top-level from-imports."""
    names = {}
    for node in root.named_children:
        if node.type != "import_from_statement":
            continue
        module = node.child_by_field_name("module_name")
        if module is None:
            continue
        origin = _text(module, content)
        for child in node.children_by_field_name("name"):
            if child.type == "aliased_import":
                name = _text(child.child_by_field_name("name"), content)
                local = _text(child.child_by_field_name("alias"), content)
            else:
                name = local = _text(child, content)
            names[local] = f"{origin}.{name}"
    return names


def _assignments(block, content):
    """(name, value node) of simple assignments directly in a block."""
    for statement in block.named_children if block is not None else ():
        if statement.type != "expression_statement" or not statement.named_children:
            continue
        node = statement.named_children[0]
        if node.type == "assignment":
            left = node.child_by_field_name("left")
            right = node.child_by_field_name("right")
            if left is not None and left.type == "identifier" and right is not None:
                yield _text(left, content), right


def _keyword_arguments(call, content):
    arguments = call.child_by_field_name("arguments")
    found = {}
    for child in arguments.named_children if arguments is not None else ():
        if child.type == "keyword_argument":
            found[_text(child.child_by_field_name("name"), content)] = (
                child.child_by_field_name("value")
            )
    return found


# The definitions last asked about, grouped by file: (definitions, how many
# there were, {file: [the file's definitions, in order]}).
_BY_FILE = None
# Lists at least this long are grouped.
_GROUPED = 1000


def _of_file(definitions, file):
    """The definitions of ``file`` among ``definitions``, in order. Every
    extractor runs once per file over the analysis's whole list, so the
    list is grouped by file once, until another list (or a longer one) is
    asked about."""
    global _BY_FILE
    if not isinstance(definitions, (list, tuple)) or len(definitions) < _GROUPED:
        # A few definitions (often one file's own) are read as they are.
        return [d for d in definitions if d.file == file]
    held = _BY_FILE
    if held is None or held[0] is not definitions or held[1] != len(definitions):
        grouped = {}
        for d in definitions:
            grouped.setdefault(d.file, []).append(d)
        held = _BY_FILE = (definitions, len(definitions), grouped)
    return held[2].get(file, ())


def forget_definitions():
    """Let go of the definitions ``_of_file`` grouped."""
    global _BY_FILE
    _BY_FILE = None


def _innermost(definitions, file, node):
    start = (node.start_point.row + 1, node.start_point.column)
    end = (node.end_point.row + 1, node.end_point.column)
    best = None
    for d in _of_file(definitions, file):
        if (d.line, d.column) <= start and end <= (d.end_line, d.end_column):
            size = (d.end_line - d.line, d.end_column - d.column)
            if best is None or size < best[0]:
                best = (size, d.id)
    return best[1] if best else None


def extract_django(tree, content, file, definitions):
    """(models, accesses) of one Python file."""
    root = tree.root_node
    imports = _python_imports(root, content)
    spans = {
        (d.line, d.column, d.end_line, d.end_column): d
        for d in _of_file(definitions, file)
    }

    def is_django(written):
        """Whether a written base or field type names django.db.models.X."""
        head, _, tail = written.partition(".")
        origin = imports.get(head)
        if tail:
            return origin == "django.db.models" and tail
        if origin and origin.startswith("django.db.models."):
            return origin.rpartition(".")[2]
        return None

    models, accesses = [], []
    for node in root.named_children:
        if node.type == "decorated_definition":
            node = node.child_by_field_name("definition")
        if node is None or node.type != "class_definition":
            continue
        definition = spans.get(
            (
                node.start_point.row + 1,
                node.start_point.column,
                node.end_point.row + 1,
                node.end_point.column,
            )
        )
        superclasses = node.child_by_field_name("superclasses")
        if definition is None or superclasses is None:
            continue
        written = [
            re.sub(r"\s+", "", _text(c, content))
            for c in superclasses.named_children
            if c.type in ("identifier", "attribute")
        ]
        body = node.child_by_field_name("body")
        meta, m2m = {}, []
        for statement in body.named_children if body is not None else ():
            if statement.type == "class_definition":
                name = statement.child_by_field_name("name")
                if name is not None and _text(name, content) == "Meta":
                    meta = dict(
                        _assignments(statement.child_by_field_name("body"), content)
                    )
        fields = []
        for statement in body.named_children if body is not None else ():
            if statement.type != "expression_statement" or not statement.named_children:
                continue
            assignment = statement.named_children[0]
            left = assignment.child_by_field_name("left")
            value = assignment.child_by_field_name("right")
            if (
                assignment.type != "assignment"
                or left is None
                or left.type != "identifier"
                or value is None
                or value.type != "call"
            ):
                continue
            callee = re.sub(
                r"\s+", "", _text(value.child_by_field_name("function"), content)
            )
            head = callee.partition(".")[0]
            last = callee.rpartition(".")[2]
            origin = imports.get(head) or ""
            if origin.startswith("django.") or origin == "django":
                if not (
                    last.endswith("Field")
                    or last in DJANGO_FOREIGN_KEYS
                    or last in DJANGO_NO_COLUMN
                ):
                    continue
                kind = last
            elif last.endswith("Field"):
                kind = "Field"
            else:
                continue
            keywords = _keyword_arguments(value, content)
            target = keywords.get("to")
            if target is None:
                arguments = value.child_by_field_name("arguments")
                positional = [
                    a
                    for a in (arguments.named_children if arguments else ())
                    if a.type not in ("keyword_argument", "comment")
                ]
                target = positional[0] if positional else None
            related = None
            if kind in DJANGO_FOREIGN_KEYS or kind in DJANGO_NO_COLUMN:
                if target is not None and target.type == "string":
                    related = (_string(target, content) or "").rpartition(".")[2]
                elif target is not None and target.type in ("identifier", "attribute"):
                    related = _text(target, content).rpartition(".")[2]
            primary = keywords.get("primary_key")
            related_query = _string(
                keywords.get("related_query_name"), content
            ) or _string(keywords.get("related_name"), content)
            fields.append(
                DjangoField(
                    _text(left, content),
                    kind,
                    _string(keywords.get("db_column"), content),
                    related or None,
                    primary is not None and _text(primary, content) == "True",
                    left.start_point.row + 1,
                    left.start_point.column,
                    related_query,
                )
            )
        for field, value in _assignments(body, content):
            if value.type != "call":
                continue
            function = value.child_by_field_name("function")
            if is_django(re.sub(r"\s+", "", _text(function, content))) != (
                "ManyToManyField"
            ):
                continue
            keywords = _keyword_arguments(value, content)
            m2m.append(
                (
                    field,
                    _string(keywords.get("db_table"), content),
                    "through" in keywords,
                )
            )

        def flag(key):
            value = meta.get(key)
            return value is not None and _text(value, content) == "True"

        models.append(
            DjangoModel(
                file,
                definition.id,
                _text(node.child_by_field_name("name"), content),
                tuple(w.rpartition(".")[2] for w in written),
                any(is_django(w) == "Model" for w in written),
                flag("abstract"),
                flag("proxy"),
                _string(meta.get("db_table"), content),
                _string(meta.get("app_label"), content),
                tuple(m2m),
                node.start_point.row + 1,
                node.start_point.column,
                tuple(fields),
                tuple(
                    (last.start_point.row + 1, last.start_point.column)
                    for c in superclasses.named_children
                    if c.type in ("identifier", "attribute")
                    and (
                        last := c
                        if c.type == "identifier"
                        else c.child_by_field_name("attribute")
                    )
                    is not None
                ),
            )
        )
    stack = [root]
    while stack:
        node = stack.pop()
        stack.extend(node.named_children)
        if node.type != "attribute":
            continue
        target = node.child_by_field_name("object")
        name = node.child_by_field_name("attribute")
        if name is None or _text(name, content) != "objects":
            continue
        # ``Model.objects`` or a module-qualified ``models.Model.objects``:
        # the model is the last name, where the index resolves it.
        while target is not None and target.type == "attribute":
            target = target.child_by_field_name("attribute")
        if target is None or target.type != "identifier":
            continue
        methods, current = [], node
        while (
            current.parent is not None
            and current.parent.type == "attribute"
            and current.parent.child_by_field_name("object") == current
        ):
            current = current.parent
            methods.append(_text(current.child_by_field_name("attribute"), content))
            if current.parent is not None and current.parent.type == "call":
                current = current.parent
        # The QuerySet goes on where a variable or a function's return
        # holds it: methods called in the same function count for this
        # access, those called in another function for an access there.
        segments = python_chain_segments(node)
        start = segments[0][0]
        for index, (scope, items) in enumerate(segments):
            called = [m for m, _ in items]
            if index == 0:
                called = methods + [
                    m for m, c in items if c.start_byte >= current.end_byte
                ]
            reads = any(m in DJANGO_READS | DJANGO_READ_WRITES for m in called)
            writes = any(m in DJANGO_WRITES | DJANGO_READ_WRITES for m in called)
            if not (reads or writes) or (index and scope == start):
                continue
            accesses.append(
                DjangoAccess(
                    file,
                    _innermost(definitions, file, node if index == 0 else items[0][1]),
                    _text(target, content),
                    reads,
                    writes,
                    target.start_point.row + 1,
                    target.start_point.column,
                )
            )
    return models, accesses


def django_app(file, labels):
    """(app directory, label) of a models module: the package holding
    ``models.py`` or the ``models`` package, labelled by its ``apps.py``
    AppConfig ``label`` when ``labels`` has one, else its directory name."""
    parts = file.split("/")
    packages = parts[:-1]
    if "models" in packages:
        parts = packages[: len(packages) - 1 - packages[::-1].index("models")]
    else:
        parts = packages
    directory = "/".join(parts)
    return directory, labels.get(directory) or (parts[-1] if parts else None)


def app_config_label(tree, content):
    """The literal ``label`` of the only AppConfig subclass in an apps.py."""
    found = []
    for node in tree.root_node.named_children:
        if node.type != "class_definition":
            continue
        superclasses = node.child_by_field_name("superclasses")
        if superclasses is None or "AppConfig" not in _text(superclasses, content):
            continue
        values = dict(_assignments(node.child_by_field_name("body"), content))
        found.append(_string(values.get("label"), content))
    return found[0] if len(found) == 1 else None


def resolve_django(models, labels):
    """{model id: (table, rule)} and [(model id, field, table)] m2m tables.

    A model is a class with a django.db.models.Model base, or a base that is
    a model by unique class name in the repository. Abstract models have no
    table; a proxy uses its first concrete base's table. Default names are
    ``{app_label}_{class name lower case}`` and ``{table}_{field}``.
    """
    by_name = {}
    for model in models:
        by_name.setdefault(model.name, []).append(model)

    def parents(model):
        return [
            by_name[b][0]
            for b in model.bases
            if len(by_name.get(b, ())) == 1 and by_name[b][0] is not model
        ]

    is_model = {}

    def model_like(model, seen=()):
        if model.model_id not in is_model:
            if model in seen:
                return False
            is_model[model.model_id] = model.django_base or any(
                model_like(p, (*seen, model)) for p in parents(model)
            )
        return is_model[model.model_id]

    tables, m2m = {}, []

    def table(model, seen=()):
        if model.abstract or not model_like(model) or model in seen:
            return None
        if model.proxy:
            for parent in parents(model):
                found = table(parent, (*seen, model))
                if found:
                    return found
            return None
        if model.db_table:
            return model.db_table.lower(), "explicit"
        label = model.app_label or django_app(model.file, labels)[1]
        if not label:
            return None
        return f"{label}_{model.name.lower()}", "default"

    def inherited_m2m(model, seen=()):
        fields = list(model.m2m)
        for parent in parents(model):
            if parent.abstract and parent not in seen:
                fields += inherited_m2m(parent, (*seen, model))
        return fields

    for model in models:
        found = table(model)
        if found is None:
            continue
        tables[model.model_id] = found
        if model.proxy:
            continue
        for field, db_table, through in inherited_m2m(model):
            if through:
                continue
            m2m.append(
                (
                    model.model_id,
                    field,
                    db_table.lower() if db_table else f"{found[0]}_{field}",
                )
            )
    return tables, m2m


# SQLAlchemy -----------------------------------------------------------------

_SQLALCHEMY = ("sqlalchemy", "flask_sqlalchemy", "sqlmodel")
SQLALCHEMY_READS = {"select"}
SQLALCHEMY_WRITES = {"insert", "update", "delete"}
# PyPika's query starts on a Query class (Query, PostgreSQLQuery, ...):
# from_ reads, into and update write.
PYPIKA_STATEMENTS = {"from_": False, "into": True, "update": True}
# PyPika's join methods on a query, which read the table they take.
PYPIKA_JOINS = frozenset(
    {"join", "inner_join", "left_join", "right_join", "outer_join", "cross_join"}
)
# Attributes of a PyPika Table that are no column of it.
PYPIKA_TABLE_ATTRIBUTES = frozenset({"star", "alias", "schema"})


@dataclass(frozen=True)
class SaMapping:
    file: str
    model_id: str
    name: str
    table: str
    line: int
    column: int
    explicit: bool = True  # False: a default naming strategy's name
    schema: str | None = None  # a TypeORM @Entity's schema option


@dataclass(frozen=True)
class SaTable:
    file: str
    owner_id: str | None  # the enclosing declaration, else the file
    table: str
    line: int
    column: int
    # The variable the Table is assigned to (``users = Table(...)``) and
    # where its name is written (byte column), for SQLAlchemy Core
    # statements on it.
    variable: str = ""
    variable_line: int = 0
    variable_column: int = 0
    # "sqlalchemy" (Table, table) or "pypika" (Table): which column syntax
    # names its columns (``t.c.name`` or ``t.name``).
    builder: str = "sqlalchemy"
    # The schema declares the table (SQLAlchemy's Table on a MetaData);
    # SQLAlchemy's table() and PyPika's Table only name it.
    declares: bool = True
    # Columns the call names (Column("name", ...)): (name, line).
    columns: tuple = ()


@dataclass(frozen=True)
class BuilderColumn:
    """A column named on a variable that may hold a query builder's table
    object: ``t.c.name``, ``t.c["name"]`` or ``t.columns.name`` (form "c",
    SQLAlchemy) or ``t.name`` and ``t.field("name")`` (form "attribute",
    PyPika)."""

    file: str
    caller_id: str | None
    variable: str
    name: str
    writes: bool
    form: str
    line: int
    column: int
    variable_line: int
    variable_column: int
    # As SaAccess.held: the table a self attribute of the class holds.
    held: tuple = ()


@dataclass(frozen=True)
class SaAccess:
    file: str
    caller_id: str | None
    model: str
    writes: bool
    # "query", "model_query", "get", "statement", "instance", or
    # "table_method": a Core statement method of a Table (users.insert()).
    how: str
    line: int
    column: int
    model_line: int = 0  # where the model's name is written (byte column)
    model_column: int = 0
    # "instance": the Session method called (add, delete, merge, refresh)
    # and where its name is written; ``model`` is the variable passed.
    method: str = ""
    method_line: int = 0
    method_column: int = 0
    # Column names the chain names by keyword or dict key: (name, writes,
    # line, byte column), for a query or statement on one mapped class.
    keys: tuple = ()
    # The name is imported into the file or assigned a Table there.
    bound: bool = False
    # The loader options of the chain (``options(joinedload(A.b))``): one
    # path per option, each step (written class or None for a string
    # attribute, attribute name, whether that step is loaded).
    loads: tuple = ()
    # The chain returns objects of the class (not a count, column values,
    # or a write), whose eager relationships load with them.
    rows: bool = False
    # The name is a member of an imported module (``db.users``): it counts
    # only as a table variable, never as a mapped class.
    member: bool = False
    # A table the same class assigns to the self attribute written
    # (``self.t = Table("t", ...)``): (table name, builder), else ().
    held: tuple = ()


@dataclass(frozen=True)
class SaRelation:
    """A ``relationship()`` (or SQLModel ``Relationship()``) attribute of a
    class body: the related class's name as written (its argument, else the
    class its annotation names), and the ``lazy`` loading it sets."""

    name: str
    target: str | None
    lazy: str | None
    line: int
    column: int


@dataclass(frozen=True)
class SaField:
    """An attribute of a class body that may map a column: ``Column(...)``
    or ``mapped_column(...)`` ("column"), ``x: Mapped[T]`` alone
    ("mapped"), or any other annotated attribute ("annotated", a column
    when the class is a SQLModel table)."""

    name: str
    column_name: str | None  # the name written in the call, else None
    kind: str
    primary: bool
    line: int
    column: int
    # The column a foreign key on it references, as written:
    # ``ForeignKey("users.id")`` or SQLModel's ``Field(foreign_key=...)``.
    references: str | None = None


@dataclass(frozen=True)
class SaClass:
    """A class of a module importing SQLAlchemy, Flask-SQLAlchemy or
    SQLModel, with what its declared bases are written as."""

    file: str
    model_id: str
    name: str
    line: int
    column: int
    # (written name, line, byte column of its last name, imported origin)
    bases: tuple[tuple[str, int, int, str | None], ...]
    table: bool  # SQLModel's ``table=True`` class keyword
    tablename: str | None
    fields: tuple = ()
    init: bool = False  # the class defines __init__
    relations: tuple = ()


SQLMODEL_BASE = "sqlmodel.SQLModel"
# Session methods taking a mapped instance, and whether they write it.
SESSION_INSTANCE_METHODS = {
    "add": True,
    "delete": True,
    "merge": True,
    "refresh": False,
}
# The scip-python symbols of those methods on SQLAlchemy's sessions.
SESSION_METHOD_SYMBOL = re.compile(
    r"scip-python python \S+ \S+ `sqlalchemy\.(?:orm\.session|orm\.scoping|"
    r"ext\.asyncio\.session|ext\.asyncio\.scoping)`/"
    r"(?:Session|scoped_session|AsyncSession|async_scoped_session)#"
    r"(add|delete|merge|refresh)\(\)\."
)


def _module_aliases(root, content):
    """{local name: module} of a module's top-level ``import x [as y]``."""
    aliases = {}
    for node in root.named_children:
        if node.type != "import_statement":
            continue
        for child in node.children_by_field_name("name"):
            if child.type == "aliased_import":
                module = _text(child.child_by_field_name("name"), content)
                aliases[_text(child.child_by_field_name("alias"), content)] = module
            else:
                module = _text(child, content)
                aliases[module.split(".")[0]] = module.split(".")[0]
    return aliases


# Class-body calls that map something other than a column of the table.
_SA_NOT_COLUMNS = {
    "relationship",
    "Relationship",
    "relation",
    "backref",
    "column_property",
    "synonym",
    "association_proxy",
    "composite",
    "deferred",
    "query_expression",
    "dynamic_loader",
}
_SA_MAPPED = re.compile(r"(?:\w+\.)*Mapped\[")


def _sa_fields(body, content):
    """The SaFields of a class body."""
    found = []
    for statement in body.named_children if body is not None else ():
        if statement.type != "expression_statement" or not statement.named_children:
            continue
        node = statement.named_children[0]
        if node.type != "assignment":
            continue
        left = node.child_by_field_name("left")
        if left is None or left.type != "identifier":
            continue
        name = _text(left, content)
        # Dunder names are SQLAlchemy's own settings; an underscored name is
        # a column like any other (``_password = Column("password")``).
        if (name.startswith("__") and name.endswith("__")) or name == "model_config":
            continue
        annotation = node.child_by_field_name("type")
        written = _text(annotation, content) if annotation is not None else ""
        if "ClassVar" in written:
            continue
        right = node.child_by_field_name("right")
        kind, column_name, primary, references = None, None, False, None
        if right is not None and right.type == "call":
            function = right.child_by_field_name("function")
            last = function
            if function is not None and function.type == "attribute":
                last = function.child_by_field_name("attribute")
            called = _text(last, content) if last is not None else ""
            keywords = _keyword_arguments(right, content)
            if called in ("column_property", "deferred"):
                # column_property(Column(...), ...): the attribute maps the
                # column it wraps.
                arguments = right.child_by_field_name("arguments")
                inner = next(
                    (
                        c
                        for c in arguments.named_children
                        if c.type not in ("keyword_argument", "comment")
                    ),
                    None,
                )
                function = (
                    inner.child_by_field_name("function")
                    if (inner is not None and inner.type == "call")
                    else None
                )
                last = function
                if function is not None and function.type == "attribute":
                    last = function.child_by_field_name("attribute")
                if last is None or _text(last, content) not in (
                    "Column",
                    "mapped_column",
                ):
                    continue
                right, called = inner, _text(last, content)
                keywords = _keyword_arguments(right, content)
            if called in ("Column", "mapped_column"):
                kind = "column"
                arguments = right.child_by_field_name("arguments")
                first = next(
                    (
                        c
                        for c in arguments.named_children
                        if c.type not in ("keyword_argument", "comment")
                    ),
                    None,
                )
                column_name = _string(first, content) or _string(
                    keywords.get("name"), content
                )
                references = _sa_foreign_key(arguments, content)
            elif called in _SA_NOT_COLUMNS or _SA_MAPPED.match(written):
                continue
            elif annotation is not None:
                kind = "annotated"
                column = keywords.get("sa_column")
                if column is not None and column.type == "call":
                    inner = _keyword_arguments(column, content)
                    arguments = column.child_by_field_name("arguments")
                    first = next(
                        (
                            c
                            for c in arguments.named_children
                            if c.type not in ("keyword_argument", "comment")
                        ),
                        None,
                    )
                    column_name = _string(first, content) or _string(
                        inner.get("name"), content
                    )
                    references = _sa_foreign_key(arguments, content)
                    keywords = {**keywords, **inner}
                references = references or _string(keywords.get("foreign_key"), content)
            value = keywords.get("primary_key")
            primary = value is not None and value.type == "true"
        elif annotation is not None:
            kind = "mapped" if _SA_MAPPED.match(written) else "annotated"
        if kind is None or (kind == "annotated" and name.startswith("_")):
            # A SQLModel (Pydantic) private attribute is no field.
            continue
        found.append(
            SaField(
                name,
                column_name,
                kind,
                primary,
                left.start_point.row + 1,
                left.start_point.column,
                references,
            )
        )
    return tuple(found)


def _sa_foreign_key(arguments, content):
    """The column a ``ForeignKey("table.column")`` among a Column's
    arguments references, as written, or None (SQLAlchemy's documented
    string form; a key written as a class attribute is not read)."""
    for argument in arguments.named_children if arguments is not None else ():
        if argument.type != "call":
            continue
        function = argument.child_by_field_name("function")
        last = function
        if function is not None and function.type == "attribute":
            last = function.child_by_field_name("attribute")
        if last is None or _text(last, content) != "ForeignKey":
            continue
        inner = argument.child_by_field_name("arguments")
        first = next(
            (
                c
                for c in (inner.named_children if inner is not None else ())
                if c.type not in ("keyword_argument", "comment")
            ),
            None,
        )
        written = _string(first, content)
        if written and "." in written:
            return written
    return None


def _sa_chain_keys(node, writes, how, content):
    """The column names a query or statement chain names after ``node``:
    keywords of filter_by (read); keywords and dict keys of values (written
    by insert and update); string keys of Query.update's dict (written). It
    stops at a join, after which filter_by names another entity."""
    keys = []

    def strings(argument, sets):
        dicts = [argument]
        if argument.type == "list":
            dicts = list(argument.named_children)
        for item in dicts:
            if item.type != "dictionary":
                continue
            for pair in item.named_children:
                key = pair.child_by_field_name("key") if pair.type == "pair" else None
                text = _string(key, content)
                if text:
                    keys.append(
                        (text, sets, key.start_point.row + 1, key.start_point.column)
                    )

    # The chain, and its calls where a variable of the function holds it.
    for method, call in python_chain_segments(node)[0][1]:
        if method in ("join", "outerjoin", "join_from", "select_from"):
            break
        arguments = call.child_by_field_name("arguments")
        children = arguments.named_children if arguments is not None else ()
        if method in ("filter_by", "values") or (
            method == "update" and how in ("query", "model_query")
        ):
            sets = method != "filter_by" and (writes or method == "update")
            for child in children:
                if child.type == "keyword_argument" and method != "update":
                    name = child.child_by_field_name("name")
                    keys.append(
                        (
                            _text(name, content),
                            sets,
                            name.start_point.row + 1,
                            name.start_point.column,
                        )
                    )
                elif method != "filter_by":
                    strings(child, sets)
    return tuple(keys)


def _sa_query_writes(node):
    """[(writes, node of the function or None)] of a legacy Query ``node``
    starts: whether delete() or update() is called on it in its own
    function (first, node None), then in each other function a variable or
    a function's return carries it to."""
    found = []
    for index, (_, items) in enumerate(python_chain_segments(node)):
        writes = any(m in ("delete", "update") for m, _ in items)
        if index == 0:
            found.append((writes, None))
        elif writes:
            found.append((True, items[0][1]))
    return found


# Loader options that load the attribute they name with the query's rows.
_SA_LOADERS = frozenset(
    {"joinedload", "selectinload", "subqueryload", "immediateload", "contains_eager"}
)
# Query methods whose result holds no mapped objects.
_SA_NO_ENTITIES = frozenset(
    {"count", "exists", "with_entities", "values", "value", "delete", "update"}
)
# lazy= settings that load a relationship whenever its parent is loaded.
SA_EAGER_LAZY = frozenset({"joined", "selectin", "subquery", "immediate"})
_SA_RELATIONSHIPS = frozenset({"relationship", "Relationship", "relation"})
# The last class name of an annotation (``Mapped[List["Address"]]``).
_SA_ANNOTATED_CLASS = re.compile(r"(\w+)['\"]?\s*\]*\s*(?:\|\s*None\s*\]*)?$")


def _sa_relations(body, content):
    """The SaRelations of a class body."""
    found = []
    for statement in body.named_children if body is not None else ():
        if statement.type != "expression_statement" or not statement.named_children:
            continue
        node = statement.named_children[0]
        if node.type != "assignment":
            continue
        left = node.child_by_field_name("left")
        right = node.child_by_field_name("right")
        if left is None or left.type != "identifier" or right is None:
            continue
        if right.type != "call":
            continue
        function = right.child_by_field_name("function")
        last = function
        if function is not None and function.type == "attribute":
            last = function.child_by_field_name("attribute")
        if last is None or _text(last, content) not in _SA_RELATIONSHIPS:
            continue
        arguments = right.child_by_field_name("arguments")
        first = next(
            (
                c
                for c in (arguments.named_children if arguments is not None else ())
                if c.type not in ("keyword_argument", "comment")
            ),
            None,
        )
        target = None
        if first is not None and first.type == "string":
            target = (_string(first, content) or "").rpartition(".")[2] or None
        elif first is not None and first.type in ("identifier", "attribute"):
            target = _text(first, content).rpartition(".")[2]
        annotation = node.child_by_field_name("type")
        if target is None and annotation is not None:
            matched = _SA_ANNOTATED_CLASS.search(_text(annotation, content))
            target = matched[1] if matched else None
        keywords = _keyword_arguments(right, content)
        lazy = _string(keywords.get("lazy"), content)
        extra = keywords.get("sa_relationship_kwargs")
        if lazy is None and extra is not None and extra.type == "dictionary":
            for pair in extra.named_children:
                key = pair.child_by_field_name("key") if pair.type == "pair" else None
                if key is not None and _string(key, content) == "lazy":
                    lazy = _string(pair.child_by_field_name("value"), content)
        found.append(
            SaRelation(
                _text(left, content),
                target,
                lazy,
                left.start_point.row + 1,
                left.start_point.column,
            )
        )
    return tuple(found)


def _sa_chain_loads(node, content):
    """The loader option paths of the chain after ``node`` (SaAccess.loads);
    None when the chain returns no mapped objects."""

    def paths(option):
        """The paths an option gives: one, or with ``.options(...)``
        on a loader, one per inner option under it."""
        function = (
            option.child_by_field_name("function") if option.type == "call" else None
        )
        if (
            function is not None
            and function.type == "attribute"
            and _text(function.child_by_field_name("attribute"), content) == "options"
        ):
            base = path(function.child_by_field_name("object"))
            if not base:
                return []
            arguments = option.child_by_field_name("arguments")
            found = [base]
            for inner in arguments.named_children if arguments else ():
                found.extend((*base, *more) for more in paths(inner))
            return found
        found = path(option)
        return [found] if found else []

    def path(option):
        steps = []
        while option is not None and option.type == "call":
            function = option.child_by_field_name("function")
            if function is None:
                return ()
            name = function
            inner = None
            if function.type == "attribute":
                name = function.child_by_field_name("attribute")
                held = function.child_by_field_name("object")
                inner = held if held is not None and held.type == "call" else None
            loader = _text(name, content)
            if loader not in _SA_LOADERS and loader != "defaultload":
                return ()
            arguments = option.child_by_field_name("arguments")
            first = next(
                (
                    c
                    for c in (arguments.named_children if arguments else ())
                    if c.type not in ("keyword_argument", "comment")
                ),
                None,
            )
            if first is not None and first.type == "attribute":
                owner = first.child_by_field_name("object")
                steps.append(
                    (
                        _text(owner, content).rpartition(".")[2],
                        _text(first.child_by_field_name("attribute"), content),
                        loader in _SA_LOADERS,
                    )
                )
            elif (
                first is not None and first.type == "string" and _string(first, content)
            ):
                for part in _string(first, content).split("."):
                    steps.append((None, part, loader in _SA_LOADERS))
            else:
                return ()
            option = inner
        return tuple(reversed(steps))

    loads = []
    current = node
    while True:
        parent = current.parent
        if (
            parent is None
            or parent.type != "attribute"
            or parent.child_by_field_name("object") != current
        ):
            break
        call = parent.parent
        if (
            call is None
            or call.type != "call"
            or call.child_by_field_name("function") != parent
        ):
            break
        method = _text(parent.child_by_field_name("attribute"), content)
        if method in _SA_NO_ENTITIES:
            # The chain returns no mapped objects to load relationships of.
            return None
        if method == "options":
            arguments = call.child_by_field_name("arguments")
            for option in arguments.named_children if arguments else ():
                loads.extend(paths(option))
        current = call
    return tuple(loads)


def _from_sqlalchemy(origin):
    return origin is not None and any(
        origin == p or origin.startswith(p + ".") for p in _SQLALCHEMY
    )


def _from_pypika(origin):
    return origin is not None and (origin == "pypika" or origin.startswith("pypika."))


def _builder_column_writes(node, content):
    """Whether a column reference is a column a PyPika write sets: the
    first argument of ``set`` or an argument of ``columns``."""
    arguments = node.parent
    if arguments is None or arguments.type != "argument_list":
        return False
    call = arguments.parent
    function = call.child_by_field_name("function") if call is not None else None
    if function is None or function.type != "attribute":
        return False
    method = _text(function.child_by_field_name("attribute"), content)
    if method == "columns":
        return True
    positional = [
        c
        for c in arguments.named_children
        if c.type not in ("keyword_argument", "comment")
    ]
    return method == "set" and bool(positional) and positional[0] == node


def _pypika_chain_keys(node, content):
    """Columns a PyPika write chain from ``node`` names as strings: the
    arguments of ``columns`` and the first argument of ``set``, each
    (name, True, line, byte column)."""
    keys, current = [], node
    while True:
        parent = current.parent
        if (
            parent is None
            or parent.type != "attribute"
            or parent.child_by_field_name("object") != current
        ):
            return tuple(keys)
        call = parent.parent
        if (
            call is None
            or call.type != "call"
            or call.child_by_field_name("function") != parent
        ):
            return tuple(keys)
        method = _text(parent.child_by_field_name("attribute"), content)
        arguments = call.child_by_field_name("arguments")
        positional = [
            c
            for c in (arguments.named_children if arguments is not None else ())
            if c.type not in ("keyword_argument", "comment")
        ]
        for argument in (
            positional
            if method == "columns"
            else positional[:1] if method == "set" else ()
        ):
            text = _string(argument, content)
            if text:
                keys.append(
                    (
                        text,
                        True,
                        argument.start_point.row + 1,
                        argument.start_point.column,
                    )
                )
        current = call


def _assigned_name(node):
    """The identifier a value is assigned to: ``x = value``, or the matching
    name of ``x, y = value, other``; else None."""
    parent = node.parent
    if parent is not None and parent.type == "expression_list":
        holder = parent.parent
        if (
            holder is None
            or holder.type != "assignment"
            or holder.child_by_field_name("right") != parent
        ):
            return None
        left = holder.child_by_field_name("left")
        if left is None or left.type not in ("pattern_list", "tuple_pattern"):
            return None
        values, names = list(parent.named_children), list(left.named_children)
        if len(values) != len(names):
            return None
        name = names[values.index(node)]
        return name if name.type == "identifier" else None
    if (
        parent is not None
        and parent.type == "assignment"
        and parent.child_by_field_name("right") == node
    ):
        name = parent.child_by_field_name("left")
        return name if name is not None and name.type == "identifier" else None
    return None


def _pypika_chain_writes(node, content):
    """Whether a PyPika query chain from ``node`` on deletes its rows."""
    current = node
    while True:
        parent = current.parent
        if (
            parent is None
            or parent.type != "attribute"
            or parent.child_by_field_name("object") != current
        ):
            return False
        call = parent.parent
        if (
            call is None
            or call.type != "call"
            or call.child_by_field_name("function") != parent
        ):
            return False
        if _text(parent.child_by_field_name("attribute"), content) == "delete":
            return True
        current = call


def extract_sqlalchemy(tree, content, file, definitions):
    """(mappings, tables, accesses, classes, columns named on variables that
    may hold a table: BuilderColumn) of one Python file."""
    root = tree.root_node
    imports = _python_imports(root, content)
    aliases = _module_aliases(root, content)
    # Mappings are read only from files that import SQLAlchemy; Session.query
    # calls are read anywhere, and count only for a mapped class's name.
    importing = any(_from_sqlalchemy(o) for o in (*imports.values(), *aliases.values()))
    spans = {
        (d.line, d.column, d.end_line, d.end_column): d
        for d in _of_file(definitions, file)
    }

    def library_name(function, library):
        """The callable of a library (``_from_sqlalchemy`` or
        ``_from_pypika``) a written function names, or None."""
        if function.type == "identifier":
            origin = imports.get(_text(function, content))
            return origin.rpartition(".")[2] if library(origin) else None
        if function.type == "attribute":
            target = function.child_by_field_name("object")
            if target is not None and target.type == "identifier":
                module = aliases.get(_text(target, content))
                if module is not None and library(module):
                    return _text(function.child_by_field_name("attribute"), content)
        return None

    def sqlalchemy_name(function):
        """The SQLAlchemy callable a written function names, or None."""
        return library_name(function, _from_sqlalchemy)

    origins = (*imports.values(), *aliases.values())
    with_pypika = any(_from_pypika(o) for o in origins)
    columns_named = []
    # Names written as a member of an imported module (``db.users``).
    module_members = set()

    def table_call(node):
        """(name, builder) of a table object a call makes with a literal
        name (SQLAlchemy's Table or table, PyPika's Table), or None."""
        if node is None or node.type != "call":
            return None
        function = node.child_by_field_name("function")
        arguments = node.child_by_field_name("arguments")
        if function is None or arguments is None:
            return None
        builder = (
            "sqlalchemy"
            if sqlalchemy_name(function) in ("Table", "table")
            else (
                "pypika"
                if with_pypika and library_name(function, _from_pypika) == "Table"
                else None
            )
        )
        first = next(
            (
                c
                for c in arguments.named_children
                if c.type not in ("keyword_argument", "comment")
            ),
            None,
        )
        name = _string(first, content) if first is not None else None
        return (name.lower(), builder) if builder and name else None

    def owning_class(node):
        while node is not None and node.type != "class_definition":
            node = node.parent
        return node

    def self_attribute(node):
        """The attribute name of ``self.name``, else None."""
        if node is None or node.type != "attribute":
            return None
        held = node.child_by_field_name("object")
        if held is None or held.type != "identifier" or _text(held, content) != "self":
            return None
        return _text(node.child_by_field_name("attribute"), content)

    # Tables a class assigns to its self attributes, by (class start byte,
    # attribute); an attribute assigned two different tables holds neither.
    self_tables = defaultdict(set)
    pending = [root] if b"self." in content else []
    while pending:
        node = pending.pop()
        pending.extend(node.named_children)
        if node.type != "assignment":
            continue
        attribute = self_attribute(node.child_by_field_name("left"))
        made = table_call(node.child_by_field_name("right")) if attribute else None
        owner = owning_class(node) if made else None
        if owner is not None:
            self_tables[(owner.start_byte, attribute)].add(made)

    def self_held(node):
        """(table name, builder) the self attribute ``node`` names holds."""
        attribute = self_attribute(node)
        owner = owning_class(node) if attribute else None
        found = self_tables.get((owner.start_byte, attribute)) if owner else None
        return next(iter(found)) if found and len(found) == 1 else ()

    def enclosing_function(node):
        while node is not None and node.type != "function_definition":
            node = node.parent
        return node

    # Local names a function binds to such an attribute (``t = self.t``),
    # by (function start byte, name).
    local_tables = defaultdict(set)
    pending = [root] if self_tables else []
    while pending:
        node = pending.pop()
        pending.extend(node.named_children)
        if node.type != "assignment":
            continue
        left = node.child_by_field_name("left")
        held = self_held(node.child_by_field_name("right"))
        function = enclosing_function(node) if held else None
        if function is not None and left is not None and left.type == "identifier":
            local_tables[(function.start_byte, _text(left, content))].add(held)

    def held_of(name):
        """(table name, builder) a name node holds through its class: the
        attribute of ``self.t``, or a local name bound to one."""
        parent = name.parent
        if (
            parent is not None
            and parent.type == "attribute"
            and parent.child_by_field_name("attribute") == name
        ):
            return self_held(parent)
        if name.type != "identifier" or not local_tables:
            return ()
        function = enclosing_function(name)
        found = (
            local_tables.get((function.start_byte, _text(name, content)))
            if function is not None
            else None
        )
        return next(iter(found)) if found and len(found) == 1 else ()

    def held_table(node):
        """The name node of a variable that may hold a table: a name, a
        member of an imported module (``db.users``: ``users``), or a self
        attribute its class assigns a table to (``self.users``: ``users``,
        with the table in ``self_held``)."""
        if node is None:
            return None
        if node.type == "identifier":
            return None if _text(node, content) in ("self", "cls") else node
        if node.type != "attribute":
            return None
        if self_held(node):
            return node.child_by_field_name("attribute")
        module = node.child_by_field_name("object")
        name = node.child_by_field_name("attribute")
        if (
            module is not None
            and module.type == "identifier"
            and _text(module, content) in (*imports, *aliases)
            and name is not None
        ):
            module_members.add(_text(name, content))
            return name
        return None

    def column_named(node, variable, name_node, name, form):
        columns_named.append(
            BuilderColumn(
                file,
                _innermost(definitions, file, node),
                _text(variable, content),
                name,
                form == "attribute" and _builder_column_writes(node, content),
                form,
                name_node.start_point.row + 1,
                name_node.start_point.column,
                variable.start_point.row + 1,
                variable.start_point.column,
                held_of(variable),
            )
        )

    def column_reference(node):
        """Record a column named on a variable (BuilderColumn)."""
        parent = node.parent
        called = (
            parent is not None
            and parent.type == "call"
            and parent.child_by_field_name("function") == node
        )
        if node.type == "subscript":
            held = node.child_by_field_name("value")
            key = node.child_by_field_name("subscript")
            name = _string(key, content)
            if (
                name
                and held is not None
                and held.type == "attribute"
                and _text(held.child_by_field_name("attribute"), content)
                in ("c", "columns")
            ):
                variable = held_table(held.child_by_field_name("object"))
                if variable is not None:
                    column_named(node, variable, key, name, "c")
            return
        target = node.child_by_field_name("object")
        attribute = node.child_by_field_name("attribute")
        if target is None or attribute is None:
            return
        name = _text(attribute, content)
        if (
            target.type == "attribute"
            and _text(target.child_by_field_name("attribute"), content)
            in ("c", "columns")
            and not called
        ):
            variable = held_table(target.child_by_field_name("object"))
            if variable is not None:
                column_named(node, variable, attribute, name, "c")
            return
        if not with_pypika:
            return
        variable = held_table(target)
        if variable is None:
            return
        if called:
            if name != "field":
                return
            arguments = parent.child_by_field_name("arguments")
            first = next(
                (c for c in arguments.named_children if c.type != "comment"), None
            )
            text = _string(first, content) if first is not None else None
            if text:
                column_named(parent, variable, first, text, "attribute")
            return
        if name.startswith("_") or name in PYPIKA_TABLE_ATTRIBUTES:
            return
        if parent is not None and parent.type == "attribute":
            above = _text(parent.child_by_field_name("attribute"), content)
            if parent.child_by_field_name("object") == node and above in (
                "c",
                "columns",
            ):
                return
        column_named(node, variable, attribute, name, "attribute")

    mappings, tables, accesses, classes = [], [], [], []
    for node in root.named_children:
        if node.type == "decorated_definition":
            node = node.child_by_field_name("definition")
        if node is None or node.type != "class_definition":
            continue
        definition = spans.get(
            (
                node.start_point.row + 1,
                node.start_point.column,
                node.end_point.row + 1,
                node.end_point.column,
            )
        )
        values = dict(_assignments(node.child_by_field_name("body"), content))
        name = _string(values.get("__tablename__"), content)
        if importing and definition is not None:
            bases, table = [], False
            superclasses = node.child_by_field_name("superclasses")
            for base in superclasses.named_children if superclasses else ():
                if base.type == "keyword_argument":
                    value = base.child_by_field_name("value")
                    table = table or (
                        _text(base.child_by_field_name("name"), content) == "table"
                        and value is not None
                        and value.type == "true"
                    )
                    continue
                last = base
                if base.type == "attribute":
                    last = base.child_by_field_name("attribute")
                elif base.type != "identifier":
                    continue
                written = _text(base, content)
                bases.append(
                    (
                        written,
                        last.start_point.row + 1,
                        last.start_point.column,
                        imports.get(written),
                    )
                )
            classes.append(
                SaClass(
                    file,
                    definition.id,
                    _text(node.child_by_field_name("name"), content),
                    node.start_point.row + 1,
                    node.start_point.column,
                    tuple(bases),
                    table,
                    name.lower() if name else None,
                    _sa_fields(node.child_by_field_name("body"), content),
                    any(
                        (
                            c.child_by_field_name("definition")
                            if c.type == "decorated_definition"
                            else c
                        ).type
                        == "function_definition"
                        and _text(
                            (
                                c.child_by_field_name("definition")
                                if c.type == "decorated_definition"
                                else c
                            ).child_by_field_name("name"),
                            content,
                        )
                        == "__init__"
                        for c in node.child_by_field_name("body").named_children
                    ),
                    _sa_relations(node.child_by_field_name("body"), content),
                )
            )
        if importing and definition is not None and name:
            mappings.append(
                SaMapping(
                    file,
                    definition.id,
                    _text(node.child_by_field_name("name"), content),
                    name.lower(),
                    node.start_point.row + 1,
                    node.start_point.column,
                )
            )

    def access(
        node,
        model,
        writes,
        how,
        method=None,
        keys=False,
        written=None,
        rows=True,
        named=None,
        member=False,
        at=None,
    ):
        loads = _sa_chain_loads(node, content) if rows and not writes else None
        accesses.append(
            SaAccess(
                file,
                _innermost(definitions, file, at or node),
                written or _text(model, content),
                writes,
                how,
                node.start_point.row + 1,
                node.start_point.column,
                model.start_point.row + 1,
                model.start_point.column,
                *(
                    (
                        _text(method, content),
                        method.start_point.row + 1,
                        method.start_point.column,
                    )
                    if method is not None
                    else ("", 0, 0)
                ),
                (
                    named
                    if named is not None
                    else _sa_chain_keys(node, writes, how, content) if keys else ()
                ),
                False,
                *(((), False) if loads is None else (loads, True)),
                member
                and model.parent is not None
                and model.parent.type == "attribute"
                and model.parent.child_by_field_name("attribute") == model,
                held_of(model),
            )
        )

    stack = [root]
    while stack:
        node = stack.pop()
        stack.extend(node.named_children)
        if node.type in ("attribute", "subscript"):
            column_reference(node)
        if node.type == "attribute":
            # Flask-SQLAlchemy's ``Model.query``, other than a call of it.
            target = node.child_by_field_name("object")
            parent = node.parent
            if (
                target is not None
                and target.type == "identifier"
                and _text(node.child_by_field_name("attribute"), content) == "query"
                and not (
                    parent is not None
                    and parent.type == "call"
                    and parent.child_by_field_name("function") == node
                )
            ):
                for writes, at in _sa_query_writes(node):
                    access(node, target, writes, "model_query", keys=True, at=at)
            continue
        if node.type != "call":
            continue
        function = node.child_by_field_name("function")
        arguments = node.child_by_field_name("arguments")
        if function is None or arguments is None:
            continue
        positional = [
            c
            for c in arguments.named_children
            if c.type not in ("keyword_argument", "comment")
        ]
        called = sqlalchemy_name(function)
        pypika = library_name(function, _from_pypika) if with_pypika else None
        if called in ("Table", "table") or pypika == "Table":
            name = _string(positional[0], content) if positional else None
            columns = []
            for argument in positional[1:] if pypika is None else ():
                inner = (
                    argument.child_by_field_name("function")
                    if argument.type == "call"
                    else None
                )
                if inner is None or sqlalchemy_name(inner) not in ("Column", "column"):
                    continue
                listed = argument.child_by_field_name("arguments")
                first = next(
                    (c for c in listed.named_children if c.type != "comment"), None
                )
                text = _string(first, content) if first is not None else None
                if text:
                    columns.append((text, first.start_point.row + 1))
            if name:
                variable = _assigned_name(node)
                tables.append(
                    SaTable(
                        file,
                        _innermost(definitions, file, node),
                        name.lower(),
                        node.start_point.row + 1,
                        node.start_point.column,
                        *(
                            (
                                _text(variable, content),
                                variable.start_point.row + 1,
                                variable.start_point.column,
                            )
                            if variable is not None
                            else ("", 0, 0)
                        ),
                        "sqlalchemy" if pypika is None else "pypika",
                        called == "Table",
                        tuple(columns),
                    )
                )
            continue
        if with_pypika and function.type == "attribute":
            # PyPika: Query.from_(t), Query.into(t), Query.update(t), and a
            # query's joins.
            method = _text(function.child_by_field_name("attribute"), content)
            target = function.child_by_field_name("object")
            if (
                method in PYPIKA_STATEMENTS
                and target.type == "identifier"
                and _from_pypika(imports.get(_text(target, content)))
            ) or method in PYPIKA_JOINS:
                table_node = held_table(positional[0]) if positional else None
                if table_node is not None:
                    access(
                        node,
                        table_node,
                        PYPIKA_STATEMENTS.get(method, False)
                        or _pypika_chain_writes(node, content),
                        "statement",
                        rows=False,
                        member=True,
                        named=(
                            _pypika_chain_keys(node, content)
                            if PYPIKA_STATEMENTS.get(method)
                            else ()
                        ),
                    )
                continue
        method = (
            _text(function.child_by_field_name("attribute"), content)
            if function.type == "attribute"
            else None
        )
        if called in SQLALCHEMY_READS | SQLALCHEMY_WRITES:
            how, writes, considered = (
                "statement",
                called in SQLALCHEMY_WRITES,
                positional[:1] if called in SQLALCHEMY_WRITES else positional,
            )
        elif method == "query":
            how, writes, considered = "query", False, positional
            # A legacy Query's delete() and update() write, where they are
            # chained or where a variable or a function's return holds it.
            later = _sa_query_writes(node)
            writes = later[0][0]
            for argument in positional[:1] if len(positional) == 1 else ():
                if argument.type == "identifier":
                    for written, at in later[1:]:
                        access(node, argument, written, how, rows=False, at=at)
        elif (
            called is None
            and method in SQLALCHEMY_READS | SQLALCHEMY_WRITES
            and not positional
            and held_table(function.child_by_field_name("object")) is not None
        ):
            # A Core Table's own statement methods, which take no positional
            # argument (Session.delete takes the instance): users.insert().
            access(
                node,
                held_table(function.child_by_field_name("object")),
                method in SQLALCHEMY_WRITES,
                "table_method",
                keys=True,
                member=True,
            )
            continue
        elif method in SESSION_INSTANCE_METHODS:
            # session.add(user): linked only where a SCIP index resolves the
            # method to SQLAlchemy's Session and infers the variable's type.
            if len(positional) == 1 and positional[0].type == "identifier":
                access(
                    node,
                    positional[0],
                    SESSION_INSTANCE_METHODS[method],
                    "instance",
                    function.child_by_field_name("attribute"),
                )
            continue
        elif method in ("get", "select_from"):
            # Session.get(Model, key) and select_from(Model): linked only
            # where a SCIP index resolves the name to a mapped class.
            how, writes, considered = "get", False, positional[:1]
        else:
            continue
        for argument in considered:
            member = (
                held_table(argument)
                if argument.type == "attribute" and how == "statement"
                else None
            )
            if member is not None:
                # select(db.users): a table variable of an imported module.
                access(
                    node,
                    member,
                    writes,
                    how,
                    keys=len(considered) == 1,
                    rows=False,
                    member=True,
                )
            written_whole = argument.type == "identifier"
            while argument.type == "attribute":
                held = argument.child_by_field_name("object")
                if held.type == "identifier" and _text(held, content) in (
                    "self",
                    "cls",
                ):
                    # ``self.model``: the model an attribute holds, named
                    # ``self.model`` and written at ``model`` (see the
                    # SQLAlchemy plugin's ``generic_models``).
                    name = argument.child_by_field_name("attribute")
                    access(
                        node,
                        name,
                        writes,
                        how,
                        written=f"{_text(held, content)}.{_text(name, content)}",
                    )
                    argument = None
                    break
                argument = held
            if argument is not None and argument.type == "identifier":
                # Keys are read for a chain on one class: filter_by names
                # the last entity, so several are ambiguous. Only a class
                # named whole returns its objects (select(User.id) does not).
                access(
                    node,
                    argument,
                    writes,
                    how,
                    keys=len(considered) == 1,
                    rows=written_whole,
                )
    bound = set(imports) | {t.variable for t in tables if t.variable} | module_members
    accesses = [replace(a, bound=a.model in bound) for a in accesses]
    columns_named = [c for c in columns_named if c.held or c.variable in bound]
    return mappings, tables, accesses, classes, columns_named


# typing's forms that wrap one type: Annotated[T, ...] and Optional[T].
_TYPING_WRAPPER = re.compile(
    r"scip-python python \S+ \S+ (?:typing|typing_extensions)/(Annotated|Optional)\."
)


def annotated_classes(references, trees, file, line, column, depth=4):
    """The parsed classes a variable referenced at ``line`` and UTF-8 byte
    ``column`` of ``file`` is declared as, read from the annotation where a
    SCIP index defines it: a parameter or annotated assignment. Every name
    in the annotation is resolved through the index (``references``, a
    ``ScipReferences``); ``Annotated[T, ...]``, ``Optional[T]`` and
    ``T | None`` give T, and a name the index resolves to a module-level
    ``Alias = <annotation>`` gives the alias's annotation. ``trees`` maps a
    file to its (content, tree). None when no index covers the file or
    nothing is declared."""
    sites = references.definition_sites(file, line, column)
    if not sites:
        return None
    found = set()
    for site_file, site_line, site_column in sites:
        node = _python_node_at(trees, site_file, site_line, site_column)
        if node is None:
            continue
        parent = node.parent
        annotation = None
        if parent is not None and parent.type in (
            "typed_parameter",
            "typed_default_parameter",
        ):
            annotation = parent.child_by_field_name("type")
        elif (
            parent is not None
            and parent.type == "assignment"
            and parent.child_by_field_name("left") == node
        ):
            annotation = parent.child_by_field_name("type")
            if annotation is None:
                found |= _call_result_classes(
                    references,
                    trees,
                    site_file,
                    parent.child_by_field_name("right"),
                    depth,
                )
        if annotation is not None:
            found |= _annotation_classes(
                references, trees, site_file, annotation, depth
            )
    return tuple(sorted(found, key=lambda d: d.id)) if found else None


# SQLAlchemy's Session.get(Model, key), which returns a Model or None.
_SESSION_GET = re.compile(
    r"scip-python python \S+ \S+ `sqlalchemy\.(?:orm\.session|orm\.scoping|"
    r"ext\.asyncio\.session|ext\.asyncio\.scoping)`/"
    r"(?:Session|scoped_session|AsyncSession|async_scoped_session)#get\(\)\."
)


def _call_result_classes(references, trees, file, node, depth):
    """Parsed classes the value of ``x = f(...)`` is declared as: the return
    annotation of the function the index resolves ``f`` to, or for
    SQLAlchemy's ``Session.get(Model, key)`` (``await`` too) the class
    ``Model`` names."""
    if node is not None and node.type == "await" and node.named_child_count == 1:
        node = node.named_children[0]
    if depth <= 0 or node is None or node.type != "call":
        return set()
    function = node.child_by_field_name("function")
    last = function
    if function is not None and function.type == "attribute":
        last = function.child_by_field_name("attribute")
    if last is None or last.type != "identifier":
        return set()
    line, column = last.start_point.row + 1, last.start_point.column
    called = references.symbols(file, line, column) or ()
    if any(_SESSION_GET.fullmatch(c) for c in called):
        arguments = node.child_by_field_name("arguments")
        positional = [
            c
            for c in (arguments.named_children if arguments else ())
            if c.type not in ("keyword_argument", "comment")
        ]
        if not positional:
            return set()
        return _annotation_classes(references, trees, file, positional[0], depth - 1)
    found = set()
    for site in references.definition_sites(file, line, column) or ():
        target = _python_node_at(trees, *site)
        parent = target.parent if target is not None else None
        if parent is not None and parent.type == "function_definition":
            found |= _annotation_classes(
                references,
                trees,
                site[0],
                parent.child_by_field_name("return_type"),
                depth - 1,
            )
    return found


@dataclass
class DjangoColumns:
    """The model fields a Django query names: ``uses`` are (model key,
    field, writes, line, column); ``complete`` is False where an argument
    is not read here (a variable, ``**kwargs``, an unknown method or
    lookup); ``rows`` is True when the query returns model rows whose
    columns are not all named (no values(), values_list(), only(), count()
    and the like)."""

    uses: list = _field(default_factory=list)
    complete: bool = True
    rows: bool = False
    # (line, column) of the arguments written whole: an entity object (a
    # variable, a call's result) saved or given to update, whose every
    # column the call may write.
    whole: set = _field(default_factory=set)
    # (relation path, related model key, line, column) of each relation
    # select_related or prefetch_related loads rows of.
    loads: list = _field(default_factory=list)


# QuerySet methods by what their arguments name.
_DJANGO_LOADS = frozenset({"select_related", "prefetch_related"})
_DJANGO_LOOKUPS = frozenset("filter exclude get get_or_create update_or_create".split())
_DJANGO_FIELD_LISTS = frozenset(
    "values values_list only defer order_by distinct select_related earliest "
    "latest".split()
)
_DJANGO_SETS = frozenset("update create".split())
_DJANGO_EXPRESSIONS = frozenset("annotate aggregate alias".split())
_DJANGO_PLAIN = frozenset(
    "all none count exists first last delete iterator reverse using "
    "select_for_update in_bulk bulk_create".split()
)
_DJANGO_NOT_ROWS = frozenset(
    "values values_list only count exists aggregate update delete in_bulk create "
    "bulk_create bulk_update".split()
)
_DJANGO_AGGREGATES = frozenset(
    "F Count Sum Avg Max Min StdDev Variance ArrayAgg StringAgg Coalesce "
    "Lower Upper Length Trunc TruncDate TruncDay ExtractYear Cast".split()
)


def _python_scope(node, kinds=("function_definition", "module")):
    scope = node.parent
    while scope is not None and scope.type not in kinds:
        scope = scope.parent
    return scope


def _python_holders(expression):
    """The expressions past ``expression`` that hold the value it computes:
    each later read of the name it is assigned to (``q = <expression>``) in
    the same function, as the object of an attribute (``q.filter``); and,
    when a function returns it, each call of that function in the module
    (``f()``, ``self.f()`` or ``cls.f()`` in its class)."""
    node = expression
    while node.parent is not None and node.parent.type in (
        "parenthesized_expression",
        "await",
    ):
        node = node.parent
    parent = node.parent
    if parent is None:
        return []
    if parent.type == "assignment" and parent.child_by_field_name("right") == node:
        left = parent.child_by_field_name("left")
        scope = _python_scope(parent)
        if left is None or left.type != "identifier" or scope is None:
            return []
        return [
            name
            for name in _descendants(scope, "identifier")
            if name.text == left.text
            and name.start_byte >= parent.end_byte
            and name.parent is not None
            and name.parent.type == "attribute"
            and name.parent.child_by_field_name("object") == name
        ]
    if parent.type != "return_statement":
        return []
    function = _python_scope(parent, ("function_definition",))
    if function is None:
        return []
    name = function.child_by_field_name("name").text
    owner = function.parent
    while owner is not None and owner.type == "decorated_definition":
        owner = owner.parent
    owner = owner.parent if owner is not None and owner.type == "block" else None
    if owner is not None and owner.type != "class_definition":
        return []
    module = function
    while module.parent is not None:
        module = module.parent
    found = []
    for call in _descendants(owner or module, "call"):
        called = call.child_by_field_name("function")
        if called is None:
            continue
        by_name = owner is None and called.type == "identifier" and called.text == name
        on_self = (
            owner is not None
            and called.type == "attribute"
            and called.child_by_field_name("attribute").text == name
            and called.child_by_field_name("object").text in (b"self", b"cls")
        )
        if by_name or on_self:
            found.append(call)
    return found


def python_method_chain(node):
    """(method, call node) of the methods called on the value ``node``
    computes, chained on it and on each expression that holds it after
    (``_python_holders``: a variable it is assigned to, a call of the
    function that returns it), in the order they are found."""
    return [item for _, items in python_chain_segments(node) for item in items]


def python_chain_segments(node):
    """The methods ``python_method_chain`` finds, by the function (or
    module) they are called in: [(scope node, [(method, call node)])], the
    scope ``node`` is written in first (even with no method)."""
    start = _python_scope(node)
    segments = {start.id if start is not None else None: (start, [])}
    stack, seen = [node], set()
    while stack:
        current = stack.pop()
        if current.id in seen or len(seen) > 64:
            continue
        seen.add(current.id)
        while (
            current.parent is not None
            and current.parent.type == "attribute"
            and current.parent.child_by_field_name("object") == current
            and current.parent.parent is not None
            and current.parent.parent.type == "call"
            and current.parent.parent.child_by_field_name("function") == current.parent
        ):
            name = current.parent.child_by_field_name("attribute")
            current = current.parent.parent
            scope = _python_scope(current)
            key = scope.id if scope is not None else None
            segments.setdefault(key, (scope, []))[1].append(
                (name.text.decode("utf-8", "replace"), current)
            )
        stack.extend(reversed(_python_holders(current)))
    return list(segments.values())


def django_chain(node):
    """(method, call node) of the QuerySet methods chained on ``node``
    (a ``Model.objects`` attribute), and on what holds its value after
    (``python_method_chain``)."""
    return python_method_chain(node)


def django_columns(chain, content, model, models, constructor=None):
    """The ``DjangoColumns`` of a QuerySet ``chain`` (django_chain) on
    ``model``, or of a ``constructor`` call ``Model(field=...)``.
    ``models`` maps a model key to {"fields": {field: (column or None,
    related model key or None)}, "pk": primary key field, "reverse":
    {lookup name: (related model key, its foreign key field)}}. Django
    takes lookups as keyword arguments and field paths as strings, which
    scip-python does not resolve to the model's fields, so they are read
    against the model's own fields."""
    found = DjangoColumns()

    def use(key, field, writes, node):
        column, _ = models.get(key, {}).get("fields", {}).get(field, (None, None))
        if column is not None:
            found.uses.append(
                (key, field, writes, node.start_point.row + 1, node.start_point.column)
            )

    def path(text, node, writes=False):
        key, parts = model, text.split("__")
        for index, part in enumerate(parts):
            entry = models.get(key, {})
            fields = entry.get("fields", {})
            if part == "pk":
                part = entry.get("pk") or part
            if part in fields:
                use(key, part, writes, node)
                related = fields[part][1]
                if writes or related is None or index + 1 == len(parts):
                    return
                key = related
                continue
            if part.endswith("_id") and fields.get(part[:-3], (None, None))[1]:
                use(key, part[:-3], writes, node)
                return
            if part in entry.get("reverse", {}) and not writes:
                key, foreign = entry["reverse"][part]
                use(key, foreign, False, node)
                continue
            if index == 0:
                found.complete = False
            return

    def keywords(arguments, writes=False):
        for argument in arguments.named_children:
            if argument.type == "keyword_argument":
                name = argument.child_by_field_name("name")
                path(name.text.decode("utf-8", "replace"), name, writes)
                expression(argument.child_by_field_name("value"))
            elif argument.type == "dictionary_splat":
                found.complete = False

    def expression(node):
        if node is None:
            return
        if node.type == "call":
            function = node.child_by_field_name("function")
            name = (function.text or b"").decode("utf-8", "replace").rpartition(".")[2]
            arguments = node.child_by_field_name("arguments")
            if arguments is None:
                return
            if name == "Q":
                keywords(arguments)
                for argument in arguments.named_children:
                    if argument.type not in ("keyword_argument", "comment"):
                        expression(argument)
                return
            if name in _DJANGO_AGGREGATES:
                first = next(
                    (a for a in arguments.named_children if a.type != "comment"),
                    None,
                )
                if first is not None and first.type == "string":
                    text = _string(first, content)
                    if text is not None:
                        path(text, first)
                elif first is not None:
                    expression(first)
                for argument in arguments.named_children:
                    if argument.type == "keyword_argument":
                        expression(argument.child_by_field_name("value"))
                return
            if name == "OuterRef":
                # A field of the outer query's model.
                found.complete = False
                return
            return
        if node.type in (
            "binary_operator",
            "boolean_operator",
            "unary_operator",
            "parenthesized_expression",
            "not_operator",
        ):
            for child in node.named_children:
                expression(child)

    def strings(arguments, writes=False):
        for argument in arguments.named_children:
            if argument.type == "string":
                text = _string(argument, content)
                if text is None:
                    found.complete = False
                    continue
                text = text.lstrip("-")
                if text and text != "?":
                    path(text, argument, writes)
            elif argument.type == "keyword_argument":
                continue
            elif argument.type != "comment":
                expression(argument)
                if argument.type != "call":
                    found.complete = False

    def loads(arguments):
        # The related models a lookup path walks to (a forward relation or
        # a reverse one), each loaded with the query's rows.
        for argument in arguments.named_children:
            text = _string(argument, content) if argument.type == "string" else None
            if text is None:
                continue
            key, walked = model, ()
            for part in text.split("__"):
                entry = models.get(key, {})
                related = entry.get("fields", {}).get(part, (None, None))[1]
                if related is None and part in entry.get("reverse", {}):
                    related = entry["reverse"][part][0]
                if related is None:
                    break
                key, walked = related, (*walked, part)
                found.loads.append(
                    (
                        walked,
                        key,
                        argument.start_point.row + 1,
                        argument.start_point.column,
                    )
                )

    if constructor is not None:
        arguments = constructor.child_by_field_name("arguments")
        if arguments is not None:
            keywords(arguments, True)
            if any(
                a.type not in ("keyword_argument", "comment")
                for a in arguments.named_children
            ):
                found.complete = False
        return found
    rows = True
    for method, call in chain:
        arguments = call.child_by_field_name("arguments")
        if arguments is None:
            continue
        if method in _DJANGO_NOT_ROWS:
            rows = False
        if method in _DJANGO_LOOKUPS:
            for argument in arguments.named_children:
                if argument.type == "keyword_argument":
                    name = argument.child_by_field_name("name")
                    text = name.text.decode("utf-8", "replace")
                    value = argument.child_by_field_name("value")
                    if text in ("defaults", "create_defaults"):
                        if value is not None and value.type == "dictionary":
                            for pair in value.named_children:
                                key = pair.child_by_field_name("key")
                                key_text = _string(key, content) if key else None
                                if pair.type != "pair" or key_text is None:
                                    found.complete = False
                                    continue
                                path(key_text, key, True)
                                expression(pair.child_by_field_name("value"))
                        else:
                            found.complete = False
                        continue
                    path(text, name)
                    if method in ("get_or_create", "update_or_create"):
                        # Not found, the lookups are written with the row.
                        path(text, name, True)
                    expression(value)
                elif argument.type == "dictionary_splat":
                    found.complete = False
                elif argument.type != "comment":
                    expression(argument)
                    if argument.type not in (
                        "call",
                        "binary_operator",
                        "unary_operator",
                        "parenthesized_expression",
                    ):
                        found.complete = False
        elif method in _DJANGO_SETS:
            keywords(arguments, True)
        elif method in _DJANGO_FIELD_LISTS:
            strings(arguments)
        if method in _DJANGO_LOADS:
            loads(arguments)
        elif method in _DJANGO_LOOKUPS | _DJANGO_SETS | _DJANGO_FIELD_LISTS:
            pass
        elif method in _DJANGO_EXPRESSIONS:
            for argument in arguments.named_children:
                if argument.type == "keyword_argument":
                    expression(argument.child_by_field_name("value"))
                elif argument.type != "comment":
                    expression(argument)
        elif method == "bulk_update":
            positional = [a for a in arguments.named_children if a.type != "comment"]
            if len(positional) > 1 and positional[1].type in ("list", "tuple"):
                for element in positional[1].named_children:
                    text = (
                        _string(element, content) if element.type == "string" else None
                    )
                    if text is None:
                        found.complete = False
                    else:
                        path(text, element, True)
            else:
                found.complete = False
        elif method not in _DJANGO_PLAIN:
            found.complete = False
    found.rows = rows
    return found


def django_historical_model(references, trees, file, line, column):
    """(app label, model name) of a historical model: the name written at
    ``line`` and ``column`` of ``file`` that a scip-python index resolves to
    a variable assigned ``<registry>.get_model("label", "Model")`` or
    ``get_model("label.Model")``, as data migrations take their models from
    the migration state's app registry. None otherwise.

    Why not a tool: the registry is the migration state Django builds at
    run time, which no index types; get_model's arguments name the model."""
    found = set()
    for site in references.definition_sites(file, line, column) or ():
        target = _python_node_at(trees, *site)
        assignment = target.parent if target is not None else None
        if (
            assignment is None
            or assignment.type != "assignment"
            or assignment.child_by_field_name("left") != target
        ):
            return None
        call = assignment.child_by_field_name("right")
        function = call.child_by_field_name("function") if call else None
        if call is None or call.type != "call" or function is None:
            return None
        content = trees[site[0]][0]
        name = (
            function.child_by_field_name("attribute")
            if function.type == "attribute"
            else function
        )
        if name is None or _text(name, content) != "get_model":
            return None
        arguments = call.child_by_field_name("arguments")
        values = [
            _string(c, content)
            for c in (arguments.named_children if arguments else ())
            if c.type != "comment"
        ]
        if len(values) == 1 and values[0] and values[0].count(".") == 1:
            values = values[0].split(".")
        if len(values) != 2 or not all(values):
            return None
        found.add((values[0], values[1]))
    return found.pop() if len(found) == 1 else None


def _python_node_at(trees, file, line, column):
    entry = trees.get(file)
    if entry is None:
        return None
    point = (line - 1, column)
    node = entry[1].root_node.descendant_for_point_range(point, point)
    return node if node is not None and node.type == "identifier" else None


def _annotation_classes(references, trees, file, node, depth):
    """Parsed classes an annotation expression names (see annotated_classes)."""
    if depth <= 0 or node is None:
        return set()
    content = trees[file][0]
    if node.type == "type" and node.named_child_count == 1:
        node = node.named_children[0]
    if node.type in ("identifier", "attribute"):
        last = (
            node if node.type == "identifier" else node.child_by_field_name("attribute")
        )
        line, column = last.start_point.row + 1, last.start_point.column
        declared = references.declarations(file, line, column, _text(last, content))
        classes = {d for d in declared or () if d.kind == "Class"}
        if classes:
            return classes
        # An alias: ``CurrentUser = Annotated[User, Depends(...)]``.
        found = set()
        for site in references.definition_sites(file, line, column) or ():
            target = _python_node_at(trees, *site)
            parent = target.parent if target is not None else None
            if (
                parent is not None
                and parent.type == "assignment"
                and parent.child_by_field_name("left") == target
                and parent.parent is not None
                and parent.parent.type == "expression_statement"
                and parent.parent.parent is not None
                and parent.parent.parent.type == "module"
            ):
                found |= _annotation_classes(
                    references,
                    trees,
                    site[0],
                    parent.child_by_field_name("right"),
                    depth - 1,
                )
        return found
    if node.type == "subscript":
        value = node.child_by_field_name("value")
        last = value
        if value is not None and value.type == "attribute":
            last = value.child_by_field_name("attribute")
        if last is None or last.type != "identifier":
            return set()
        wrapped = any(
            _TYPING_WRAPPER.fullmatch(s)
            for s in references.symbols(
                file, last.start_point.row + 1, last.start_point.column
            )
            or ()
        )
        subscripts = node.children_by_field_name("subscript")
        if not wrapped or not subscripts:
            return set()
        return _annotation_classes(references, trees, file, subscripts[0], depth - 1)
    if (
        node.type == "binary_operator"
        and _text(node.child_by_field_name("operator"), content) == "|"
    ):
        operands = [
            node.child_by_field_name("left"),
            node.child_by_field_name("right"),
        ]
        operands = [o for o in operands if o is not None and o.type != "none"]
        if len(operands) == 1:
            return _annotation_classes(references, trees, file, operands[0], depth - 1)
    return set()


def sqlmodel_default_mappings(classes, references, mappings):
    """SaMappings, by SQLModel's default name (the class name lowercased),
    of the ``table=True`` classes without ``__tablename__`` that inherit
    from ``sqlmodel.SQLModel``. A base is followed to the class a SCIP index
    (``references``, a ``ScipReferences``) resolves it to, or, in a file no
    index covers, to the class of that name in the same file."""
    by_id = {c.model_id: c for c in classes}
    by_name = defaultdict(list)
    for c in classes:
        by_name[(c.file, c.name)].append(c)
    explicit = {m.model_id for m in mappings}
    known = {}

    def derived(c, seen):
        if c.model_id in known:
            return known[c.model_id]
        if c.model_id in seen:
            return False
        seen.add(c.model_id)
        found = False
        for name, line, column, origin in c.bases:
            if origin == SQLMODEL_BASE:
                found = True
                break
            declared = references.declarations(
                c.file, line, column, name.rsplit(".", 1)[-1]
            )
            bases = (
                by_name.get((c.file, name), ())
                if declared is None
                else [by_id[d.id] for d in declared if d.id in by_id]
            )
            if any(derived(b, seen) for b in bases):
                found = True
                break
        known[c.model_id] = found
        return found

    return [
        SaMapping(c.file, c.model_id, c.name, c.name.lower(), c.line, c.column, False)
        for c in classes
        if c.table
        and c.tablename is None
        and c.model_id not in explicit
        and derived(c, set())
    ]


# Modules whose import marks a Python module as one that runs SQL.
PYTHON_SQL_MODULES = (
    "sqlite3",
    "psycopg2",
    "psycopg",
    "pymysql",
    "MySQLdb",
    "mysql.connector",
    "cx_Oracle",
    "oracledb",
    "pyodbc",
    "pg8000",
    "asyncpg",
    "aiosqlite",
    "aiomysql",
    "aiopg",
    "duckdb",
    "databases",
    "sqlalchemy",
    "flask_sqlalchemy",
    "sqlmodel",
    "django.db",
)
# DB-API, asyncpg, SQLAlchemy and Django methods whose first argument is SQL.
PYTHON_SQL_METHODS = {
    "execute",
    "executemany",
    "executescript",
    "exec_driver_sql",
    "fetch",
    "fetchrow",
    "fetchval",
    "raw",
}
SQL_VERBS = {
    "select",
    "with",
    "insert",
    "update",
    "delete",
    "merge",
    "replace",
    "truncate",
}


def _python_sql_text(node, content, imports, aliases):
    """The SQL text of an expression: string literals, implicit
    concatenation, f-strings and ``%``/``format`` templates (what they
    interpolate becomes PLACEHOLDER), and SQLAlchemy ``text(...)``; else None."""
    if node is None:
        return None
    if node.type == "string":
        prefix = _text(node, content).split("'")[0].split('"')[0].lower()
        if "b" in prefix:
            return None
        parts = []
        for child in node.named_children:
            if child.type == "string_content":
                parts.append(_text(child, content))
            elif child.type == "interpolation":
                if "f" not in prefix:
                    return None
                parts.append(PLACEHOLDER)
        return "".join(parts)
    if node.type == "concatenated_string":
        parts = [
            _python_sql_text(c, content, imports, aliases) for c in node.named_children
        ]
        return None if None in parts else "".join(parts)
    if node.type == "parenthesized_expression" and node.named_children:
        return _python_sql_text(node.named_children[0], content, imports, aliases)
    if node.type == "binary_operator":
        operator = node.child_by_field_name("operator")
        left = _python_sql_text(
            node.child_by_field_name("left"), content, imports, aliases
        )
        if left is None or operator is None:
            return None
        if _text(operator, content) == "%":
            return re.sub(
                r"%(?:\([^)]*\))?[-#0 +]*\d*(?:\.\d+)?[sdirf]", PLACEHOLDER, left
            )
        if _text(operator, content) == "+":
            right = _python_sql_text(
                node.child_by_field_name("right"), content, imports, aliases
            )
            return left + (PLACEHOLDER if right is None else right)
        return None
    if node.type == "call":
        function = node.child_by_field_name("function")
        arguments = node.child_by_field_name("arguments")
        first = (
            next((c for c in arguments.named_children if c.type != "comment"), None)
            if arguments is not None
            else None
        )
        if function is not None and function.type == "attribute":
            name = _text(function.child_by_field_name("attribute"), content)
            owner = function.child_by_field_name("object")
            if name == "format":
                template = _python_sql_text(owner, content, imports, aliases)
                return (
                    None
                    if template is None
                    else re.sub(r"\{[^{}]*\}", PLACEHOLDER, template)
                )
            if name == "text" and owner.type == "identifier":
                module = aliases.get(_text(owner, content)) or imports.get(
                    _text(owner, content)
                )
                if _from_sqlalchemy(module):
                    return _python_sql_text(first, content, imports, aliases)
            return None
        if function is not None and function.type == "identifier":
            if _text(function, content) == "text" and _from_sqlalchemy(
                imports.get("text")
            ):
                return _python_sql_text(first, content, imports, aliases)
    return None


def _imports_any(imports, aliases, modules):
    origins = list(imports.values()) + list(aliases.values())
    return any(o == m or o.startswith(m + ".") for o in origins for m in modules)


# psycopg's row factory that builds each row as ``cls(**row)``: the
# documented ``psycopg.rows.class_row``, by its scip-python symbol.
PSYCOPG_CLASS_ROW_SYMBOL = re.compile(
    r"scip-python python psycopg \S+ `?psycopg\.rows`?/class_row\(\)\."
)


def python_row_classes(tree):
    """{(line, column) of a Python call that runs SQL on a cursor (as
    extract_python_sql places it): ((line, column) of the row factory
    called, (line, column) of the class named)} for cursors made with
    ``row_factory=<factory>(<class>)`` (``with x.cursor(row_factory=...)
    as cur``, ``cur = x.cursor(row_factory=...)``) or given one
    (``cur.row_factory = <factory>(<class>)``), and calls of
    PYTHON_SQL_METHODS on that name later in the same function. Which
    factory it is is left to the caller (PSYCOPG_CLASS_ROW_SYMBOL)."""
    found = {}
    for call in _descendants(tree.root_node, "call"):
        arguments = call.child_by_field_name("arguments")
        named = [
            c
            for c in (arguments.named_children if arguments else ())
            if c.type != "comment"
        ]
        if len(named) != 1 or named[0].type not in ("identifier", "attribute"):
            continue
        factory = call.child_by_field_name("function")
        if factory is None or factory.type not in ("identifier", "attribute"):
            continue
        if factory.type == "attribute":
            factory = factory.child_by_field_name("attribute")
        target = named[0]
        if target.type == "attribute":
            target = target.child_by_field_name("attribute")
        variable, start = None, None
        parent = call.parent
        if (
            parent is not None
            and parent.type == "keyword_argument"
            and parent.child_by_field_name("name").text == b"row_factory"
            and parent.parent is not None
            and parent.parent.parent is not None
            and parent.parent.parent.type == "call"
        ):
            made = parent.parent.parent
            holder = made.parent
            if holder is not None and holder.type == "as_pattern":
                alias = holder.child_by_field_name("alias")
                names = [n for n in _descendants(alias, "identifier")] if alias else []
                variable = names[0] if len(names) == 1 else None
            elif holder is not None and holder.type == "assignment":
                left = holder.child_by_field_name("left")
                variable = (
                    left if left is not None and left.type == "identifier" else None
                )
            start = made.end_point
        elif parent is not None and parent.type == "assignment":
            left = parent.child_by_field_name("left")
            if (
                left is not None
                and left.type == "attribute"
                and left.child_by_field_name("attribute").text == b"row_factory"
                and left.child_by_field_name("object").type == "identifier"
            ):
                variable = left.child_by_field_name("object")
                start = parent.end_point
        if variable is None:
            continue
        scope = call.parent
        while scope is not None and scope.type not in ("function_definition", "module"):
            scope = scope.parent
        if scope is None:
            continue
        for use in _descendants(scope, "call"):
            function = use.child_by_field_name("function")
            if (
                use.start_point < start
                or function is None
                or function.type != "attribute"
                or function.child_by_field_name("object").text != variable.text
                or function.child_by_field_name("attribute").text.decode()
                not in PYTHON_SQL_METHODS
            ):
                continue
            found[(use.start_point.row + 1, use.start_point.column)] = (
                (factory.start_point.row + 1, factory.start_point.column),
                (target.start_point.row + 1, target.start_point.column),
            )
    return found


def python_class_fields(tree, line, column):
    """[(field name, line)] of the Python class whose name is at ``line``
    and ``column``: its annotated class-level names, the keyword arguments
    a dataclass, attrs, pydantic or NamedTuple class is built with
    (``ClassVar`` annotations left out); None when no class is there."""
    point = (line - 1, column)
    node = tree.root_node.named_descendant_for_point_range(point, point)
    declaration = node.parent if node is not None else None
    if (
        declaration is None
        or declaration.type != "class_definition"
        or declaration.child_by_field_name("name") != node
    ):
        return None
    fields = []
    for statement in declaration.child_by_field_name("body").named_children:
        if statement.type != "expression_statement" or not statement.named_children:
            continue
        assignment = statement.named_children[0]
        if assignment.type != "assignment":
            continue
        left = assignment.child_by_field_name("left")
        annotation = assignment.child_by_field_name("type")
        if left is None or left.type != "identifier" or annotation is None:
            continue
        if b"ClassVar" in annotation.text:
            continue
        fields.append(
            (left.text.decode("utf-8", "replace"), statement.start_point.row + 1)
        )
    return fields


# Tortoise ORM: a class extending tortoise's Model (directly or through
# models of the project) maps to Meta.table, else its class name in lower
# case (Tortoise's own default, apps.py); queries are its class methods
# (User.filter(...), User.create(...)) and instance save()/delete().
TORTOISE_MODULE = "tortoise"
TORTOISE_READS = frozenset(DJANGO_READS) | {
    "get_or_none",
    "limit",
    "offset",
    "group_by",
}
TORTOISE_WRITES = frozenset(DJANGO_WRITES)
TORTOISE_READ_WRITES = frozenset(DJANGO_READ_WRITES)
# Methods whose keyword arguments name the fields rows are picked by, and
# those whose keyword arguments set fields.
TORTOISE_KEY_READS = frozenset(
    {"filter", "exclude", "get", "get_or_none", "get_or_create", "update_or_create"}
)
TORTOISE_KEY_WRITES = frozenset({"create", "update"})
# Relation fields holding a column (<name>_id unless source_field), and
# relation fields with no column on the model's table.
TORTOISE_KEYS = frozenset({"ForeignKeyField", "OneToOneField"})
TORTOISE_NO_COLUMN = frozenset(
    {"ManyToManyField", "BackwardFKRelation", "BackwardOneToOneRelation"}
)


@dataclass(frozen=True)
class TortoiseModel:
    file: str
    model_id: str | None
    name: str
    # Written bases: "tortoise" for tortoise's Model, else the class name.
    bases: tuple
    abstract: bool
    table: str | None  # Meta.table
    # (field name, column, primary key) of each column field, in order.
    fields: tuple
    line: int
    column: int


@dataclass(frozen=True)
class TortoiseAccess:
    file: str
    caller_id: str | None
    model: str  # the class name written (last dotted part)
    reads: bool
    writes: bool
    line: int
    column: int
    # (field name, sets) of the keyword arguments naming fields.
    keys: tuple = ()


def _tortoise_names(root, content):
    """(models, fields): the names a module binds to tortoise's Model class
    and to its fields module (or field classes, by name)."""
    model_names, field_modules, field_classes = set(), set(), {}
    for node in root.named_children:
        if node.type != "import_from_statement":
            continue
        module = node.child_by_field_name("module_name")
        origin = _text(module, content) if module is not None else ""
        if origin != TORTOISE_MODULE and not origin.startswith(TORTOISE_MODULE + "."):
            continue
        for child in node.children_by_field_name("name"):
            if child.type == "aliased_import":
                name = _text(child.child_by_field_name("name"), content)
                local = _text(child.child_by_field_name("alias"), content)
            else:
                name = local = _text(child, content)
            if name == "Model":
                model_names.add(local)
            elif name == "fields" and origin == TORTOISE_MODULE:
                field_modules.add(local)
            elif name == "models" and origin == TORTOISE_MODULE:
                model_names.add(local + ".Model")
            elif origin == TORTOISE_MODULE + ".fields" or name.endswith("Field"):
                field_classes[local] = name
    return model_names, field_modules, field_classes


def _model_receivers(root, content):
    """(model_of, instance_model) for a Python module: the class name a
    receiver writes (User, models.User, capitalized), and the class whose
    instance a name holds (self in a class body; a name its function
    assigns only from the class's constructor or queries, or types as
    it)."""

    def model_of(node):
        """The class name a receiver writes: User, models.User."""
        if node is None or node.type not in ("identifier", "attribute"):
            return None
        written = _text(node, content).rpartition(".")[2]
        return written if written[:1].isupper() else None

    def scope_of(node):
        # The tree's root when nothing encloses the node: a file that does
        # not parse has an ERROR root rather than a module.
        scope = node
        while scope.parent is not None:
            scope = scope.parent
            if scope.type in ("function_definition", "module"):
                break
        return scope

    def annotated(annotation):
        """The class an annotation names (User, models.User, Optional[User],
        User | None), or None."""
        text = re.sub(r"\s+", "", _text(annotation, content))
        match = re.fullmatch(r"(?:Optional\[)?([\w.]+)\]?(?:\|None)?", text)
        if match is None or text.count("[") != text.count("]"):
            return None
        written = match.group(1).rpartition(".")[2]
        return written if written[:1].isupper() else None

    # Names holding a model instance, by the function declaring them:
    # assigned X(...) or a query of X, or a parameter typed X.
    instances = defaultdict(set)
    for node in _descendants(root, "assignment"):
        left = node.child_by_field_name("left")
        right = node.child_by_field_name("right")
        if left is None or left.type != "identifier" or right is None:
            continue
        value = right
        if value.type == "await" and value.named_children:
            value = value.named_children[0]
        model = None
        if value.type == "call":
            function = value.child_by_field_name("function")
            if function is not None and function.type == "identifier":
                model = model_of(function)
            else:
                inner = value
                while inner is not None and inner.type == "call":
                    function = inner.child_by_field_name("function")
                    if function is None or function.type != "attribute":
                        break
                    receiver = function.child_by_field_name("object")
                    if receiver is not None and receiver.type == "call":
                        inner = receiver
                        continue
                    model = model_of(receiver)
                    break
        annotation = node.child_by_field_name("type")
        if annotation is not None:
            model = annotated(annotation)
        instances[scope_of(node).id, _text(left, content)].add(model)
    for node in _descendants(root, "typed_parameter"):
        name = next((c for c in node.named_children if c.type == "identifier"), None)
        annotation = node.child_by_field_name("type")
        if name is None or annotation is None:
            continue
        instances[scope_of(node).id, _text(name, content)].add(annotated(annotation))
    owners = {
        key: next(iter(found))
        for key, found in instances.items()
        if len(found) == 1 and None not in found
    }

    def instance_model(receiver):
        if receiver is None:
            return None
        if receiver.type == "identifier" and _text(receiver, content) == "self":
            scope = receiver.parent
            while scope is not None and scope.type != "class_definition":
                scope = scope.parent
            if scope is None:
                return None
            return _text(scope.child_by_field_name("name"), content)
        if receiver.type != "identifier":
            return None
        scope = receiver.parent
        written = _text(receiver, content)
        while scope is not None:
            if scope.type in ("function_definition", "module"):
                if (scope.id, written) in owners:
                    return owners[scope.id, written]
                if (scope.id, written) in instances:
                    return None
            scope = scope.parent
        return None


    return model_of, instance_model

def extract_tortoise(tree, content, file, definitions):
    """(models, accesses) of one Python file using Tortoise ORM: model
    classes with their table and column fields, and the queries the file
    makes through a model class or an instance of one. Model names are
    resolved by the caller."""
    root = tree.root_node
    model_names, field_modules, field_classes = _tortoise_names(root, content)
    models = []
    for node in _descendants(root, "class_definition"):
        name_node = node.child_by_field_name("name")
        supers = node.child_by_field_name("superclasses")
        if name_node is None or supers is None:
            continue
        bases = []
        for base in supers.named_children:
            written = _text(base, content)
            if written in model_names:
                bases.append("tortoise")
            elif base.type in ("identifier", "attribute"):
                bases.append(written.rpartition(".")[2])
        if not bases:
            continue
        body = node.child_by_field_name("body")
        table, abstract, fields = None, False, []
        for statement in body.named_children if body is not None else ():
            if statement.type == "class_definition":
                if _text(statement.child_by_field_name("name"), content) != "Meta":
                    continue
                for key, value in _assignments(
                    statement.child_by_field_name("body"), content
                ):
                    if key == "table":
                        table = _string(value, content)
                    elif key == "abstract":
                        abstract = _text(value, content) == "True"
                continue
            if statement.type != "expression_statement" or not statement.named_children:
                continue
            assignment = statement.named_children[0]
            if assignment.type != "assignment":
                continue
            left = assignment.child_by_field_name("left")
            right = assignment.child_by_field_name("right")
            if left is None or left.type != "identifier" or right is None:
                continue
            if right.type != "call":
                continue
            function = right.child_by_field_name("function")
            written = _text(function, content) if function is not None else ""
            head, _, kind = written.rpartition(".")
            if head:
                if head not in field_modules:
                    continue
            elif written in field_classes:
                kind = field_classes[written]
            else:
                continue
            if kind in TORTOISE_NO_COLUMN or not kind.endswith(("Field", "Relation")):
                continue
            keywords = _keyword_arguments(right, content)
            field_name = _text(left, content)
            source = _string(keywords.get("source_field"), content)
            column = source or (
                f"{field_name}_id" if kind in TORTOISE_KEYS else field_name
            )
            primary = any(
                _text(keywords.get(k), content) == "True"
                for k in ("pk", "primary_key")
                if keywords.get(k) is not None
            )
            fields.append((field_name, column, primary))
        models.append(
            TortoiseModel(
                file,
                _innermost(definitions, file, name_node),
                _text(name_node, content),
                tuple(bases),
                abstract,
                table,
                tuple(fields),
                name_node.start_point.row + 1,
                name_node.start_point.column,
            )
        )

    def chain(call):
        """[(node in the function, methods, keys)] of the methods called on
        this call's queryset: from the call up and where a variable or a
        function's return holds it, by the function they are called in
        (this call's first)."""
        found = []
        segments = python_chain_segments(call)
        for index, (_, items) in enumerate(segments):
            if index == 0:
                own = call.child_by_field_name("function")
                items = [
                    (_text(own.child_by_field_name("attribute"), content), call),
                    *items,
                ]
            if not items:
                continue
            methods, keys = [], []
            for method, node in items:
                methods.append(method)
                for key in _keyword_arguments(node, content):
                    if method in TORTOISE_KEY_READS:
                        keys.append((key.split("__")[0], False))
                    elif method in TORTOISE_KEY_WRITES:
                        keys.append((key.split("__")[0], True))
            found.append((call if index == 0 else items[0][1], methods, keys))
        return found

    model_of, instance_model = _model_receivers(root, content)

    accesses = []
    for call in _descendants(root, "call"):
        function = call.child_by_field_name("function")
        if function is None or function.type != "attribute":
            continue
        receiver = function.child_by_field_name("object")
        method = _text(function.child_by_field_name("attribute"), content)
        if method in ("save", "delete", "refresh_from_db", "fetch_related"):
            model = instance_model(receiver)
            if model is not None:
                where = function.child_by_field_name("attribute")
                writes = method in ("save", "delete")
                accesses.append(
                    TortoiseAccess(
                        file,
                        _innermost(definitions, file, call),
                        model,
                        not writes,
                        writes,
                        where.start_point.row + 1,
                        where.start_point.column,
                    )
                )
                continue
        model = model_of(receiver)
        if model is None or receiver.type == "call":
            continue
        if method not in TORTOISE_READS | TORTOISE_WRITES | TORTOISE_READ_WRITES:
            continue
        where = function.child_by_field_name("attribute")
        for index, (anchor, methods, keys) in enumerate(chain(call)):
            names = set(methods)
            writes = bool(names & (TORTOISE_WRITES | TORTOISE_READ_WRITES))
            reads = bool(names & (TORTOISE_READS | TORTOISE_READ_WRITES))
            if index == 0:
                reads = reads or not writes
            elif not (reads or writes or keys):
                continue
            accesses.append(
                TortoiseAccess(
                    file,
                    _innermost(definitions, file, anchor),
                    model,
                    reads,
                    writes,
                    where.start_point.row + 1,
                    where.start_point.column,
                    tuple(dict.fromkeys(keys)),
                )
            )
    return models, accesses


# peewee (and its playhouse extensions).
PEEWEE_MODULES = ("peewee", "playhouse")
# The model classes peewee and playhouse declare, for modules that import
# them with ``*``.
PEEWEE_MODEL_CLASSES = frozenset({"Model", "FTSModel", "FTS5Model", "VirtualModel"})
PEEWEE_READS = frozenset(
    {"select", "get", "get_or_none", "get_by_id", "filter", "exists", "count"}
)
PEEWEE_WRITES = frozenset(
    {
        "create",
        "insert",
        "insert_many",
        "insert_from",
        "replace",
        "replace_many",
        "update",
        "delete",
        "delete_by_id",
        "bulk_create",
        "bulk_update",
        "set_by_id",
    }
)
PEEWEE_READ_WRITES = frozenset({"get_or_create"})
PEEWEE_KEY_READS = frozenset({"get", "get_or_none", "filter", "get_or_create"})
PEEWEE_KEY_WRITES = frozenset({"create", "insert", "update", "replace"})
# Methods whose model arguments a query also reads (joins, selected models).
PEEWEE_MODEL_ARGUMENTS = frozenset({"join", "join_from", "switch", "select"})
PEEWEE_KEYS = frozenset({"ForeignKeyField", "DeferredForeignKey"})
PEEWEE_NO_COLUMN = frozenset({"ManyToManyField", "DeferredThroughModel"})
PEEWEE_PRIMARY = frozenset(
    {
        "AutoField",
        "BigAutoField",
        "PrimaryKeyField",
        "IdentityField",
        "RowIDField",
        "DocIDField",
    }
)


@dataclass(frozen=True)
class PeeweeModel:
    file: str
    model_id: str | None
    name: str
    # Written bases: "peewee" for peewee's Model, "peewee:virtual" for
    # another of its model classes, else the class name.
    bases: tuple
    # Meta options read: table_name (or peewee 2's db_table),
    # legacy_table_names, table_function, primary_key.
    meta: tuple
    # (field name, column, primary key) of each column field, in order.
    fields: tuple
    line: int
    column: int


@dataclass(frozen=True)
class PeeweeUse:
    """A query through a model class or instance (``field`` None), or a
    field of a model read or written (``Model.field``, a keyword)."""

    file: str
    caller_id: str | None
    model: str
    reads: bool
    writes: bool
    line: int
    column: int
    field: str | None = None
    # A model whose query this joins or selects ``model`` in.
    through: str | None = None


def _peewee_names(root, content):
    """(models, modules, fields, star): names bound to peewee's model
    classes, to peewee or playhouse modules, and to their field classes,
    and whether the module imports one of them with ``*``."""
    models, fields, star = set(), set(), False
    modules = {
        alias
        for alias, module in _module_aliases(root, content).items()
        if module.split(".")[0] in PEEWEE_MODULES
    }
    for node in root.named_children:
        if node.type != "import_from_statement":
            continue
        module = node.child_by_field_name("module_name")
        origin = _text(module, content) if module is not None else ""
        if origin.split(".")[0] not in PEEWEE_MODULES:
            continue
        if any(c.type == "wildcard_import" for c in node.named_children):
            star = True
        for child in node.children_by_field_name("name"):
            if child.type == "aliased_import":
                name = _text(child.child_by_field_name("name"), content)
                local = _text(child.child_by_field_name("alias"), content)
            else:
                name = local = _text(child, content)
            if name.endswith("Model"):
                models.add(local)
            elif name.endswith("Field") or name == "DeferredForeignKey":
                fields.add(local)
    return models, modules, fields, star


def extract_peewee(tree, content, file, definitions):
    """(models, uses) of one Python module using peewee: model classes with
    their Meta options and column fields, and the queries, joins and field
    references the module makes through a model class or an instance of
    one. Model names are resolved by the caller."""
    root = tree.root_node
    model_names, modules, field_names, star = _peewee_names(root, content)
    # Models are declared where peewee is imported; queries anywhere.
    declares = bool(model_names or modules or field_names or star)

    def field_class(function):
        written = _text(function, content)
        head, _, kind = written.rpartition(".")
        if head:
            return kind if head.split(".")[0] in modules else None
        if written in field_names or (
            star and (written.endswith("Field") or written == "DeferredForeignKey")
        ):
            return written
        return None

    models = []
    for node in _descendants(root, "class_definition") if declares else ():
        name_node = node.child_by_field_name("name")
        supers = node.child_by_field_name("superclasses")
        if name_node is None or supers is None:
            continue
        bases = []
        for base in supers.named_children:
            written = _text(base, content)
            head, _, last = written.rpartition(".")
            if (
                written in model_names
                or (star and written in PEEWEE_MODEL_CLASSES)
                or (head.split(".")[0] in modules and last.endswith("Model"))
            ):
                # Virtual (full-text search) models have no implicit id.
                bases.append("peewee" if last == "Model" else "peewee:virtual")
            elif base.type in ("identifier", "attribute"):
                bases.append(last)
        if not bases:
            continue
        body = node.child_by_field_name("body")
        meta, fields = [], []
        for statement in body.named_children if body is not None else ():
            if statement.type == "class_definition":
                if _text(statement.child_by_field_name("name"), content) != "Meta":
                    continue
                for key, value in _assignments(
                    statement.child_by_field_name("body"), content
                ):
                    if key in ("table_name", "db_table"):
                        meta.append(("table_name", _string(value, content)))
                    elif key in ("legacy_table_names", "table_function", "primary_key"):
                        meta.append((key, _text(value, content)))
                continue
            if statement.type != "expression_statement" or not statement.named_children:
                continue
            assignment = statement.named_children[0]
            if assignment.type != "assignment":
                continue
            left = assignment.child_by_field_name("left")
            right = assignment.child_by_field_name("right")
            if left is None or left.type != "identifier" or right is None:
                continue
            if right.type != "call":
                continue
            kind = field_class(right.child_by_field_name("function"))
            if kind is None or kind in PEEWEE_NO_COLUMN:
                continue
            keywords = _keyword_arguments(right, content)
            field_name = _text(left, content)
            column = _string(keywords.get("column_name"), content)
            if not column and kind in PEEWEE_KEYS:
                column = (
                    field_name if field_name.endswith("_id") else f"{field_name}_id"
                )
            primary = kind in PEEWEE_PRIMARY or (
                keywords.get("primary_key") is not None
                and _text(keywords["primary_key"], content) == "True"
            )
            fields.append((field_name, column or field_name, primary))
        models.append(
            PeeweeModel(
                file,
                _innermost(definitions, file, name_node),
                _text(name_node, content),
                tuple(bases),
                tuple(meta),
                tuple(fields),
                name_node.start_point.row + 1,
                name_node.start_point.column,
            )
        )

    model_of, instance_model = _model_receivers(root, content)

    def caller(node):
        return _innermost(definitions, file, node)

    def root_of(call):
        """The receiver a call chain starts at (``User`` of
        ``User.select().join(Team)``)."""
        node = call
        while node is not None and node.type == "call":
            function = node.child_by_field_name("function")
            if function is None or function.type != "attribute":
                return None
            node = function.child_by_field_name("object")
        return node

    uses = []
    for call in _descendants(root, "call"):
        function = call.child_by_field_name("function")
        if function is None or function.type != "attribute":
            continue
        receiver = function.child_by_field_name("object")
        where = function.child_by_field_name("attribute")
        method = _text(where, content)
        line, column = where.start_point.row + 1, where.start_point.column
        if method in ("save", "delete_instance"):
            model = instance_model(receiver)
            if model is not None:
                uses.append(
                    PeeweeUse(file, caller(call), model, False, True, line, column)
                )
                continue
        if method in PEEWEE_MODEL_ARGUMENTS:
            start = model_of(root_of(call))
            arguments = call.child_by_field_name("arguments")
            for argument in arguments.named_children if arguments else ():
                model = model_of(argument)
                if start and model and argument.type == "identifier":
                    uses.append(
                        PeeweeUse(
                            file,
                            caller(call),
                            model,
                            True,
                            False,
                            argument.start_point.row + 1,
                            argument.start_point.column,
                            through=start,
                        )
                    )
        model = model_of(receiver)
        if model is None or receiver.type == "call":
            continue
        if method not in PEEWEE_READS | PEEWEE_WRITES | PEEWEE_READ_WRITES:
            continue
        writes = method in PEEWEE_WRITES | PEEWEE_READ_WRITES
        reads = method not in PEEWEE_WRITES
        uses.append(PeeweeUse(file, caller(call), model, reads, writes, line, column))
        for key, value in _keyword_arguments(call, content).items():
            if key == "defaults" or not (
                method in PEEWEE_KEY_READS or method in PEEWEE_KEY_WRITES
            ):
                continue
            uses.append(
                PeeweeUse(
                    file,
                    caller(call),
                    model,
                    method in PEEWEE_KEY_READS,
                    method in PEEWEE_KEY_WRITES,
                    value.start_point.row + 1,
                    value.start_point.column,
                    field=key.split("__")[0],
                )
            )
    # Model.field read wherever it is written; a key of a dict given to an
    # update, insert or replace is written.
    for node in _descendants(root, "attribute"):
        receiver = node.child_by_field_name("object")
        attribute = node.child_by_field_name("attribute")
        parent = node.parent
        if (
            receiver is None
            or receiver.type != "identifier"
            or attribute is None
            or (
                parent is not None
                and parent.type == "call"
                and parent.child_by_field_name("function") == node
            )
        ):
            continue
        model = model_of(receiver)
        if model is None:
            continue
        writes = False
        if (
            parent is not None
            and parent.type == "pair"
            and parent.child_by_field_name("key") == node
        ):
            call = parent.parent
            while call is not None and call.type in ("dictionary", "argument_list"):
                call = call.parent
            function = (
                call.child_by_field_name("function") if call is not None else None
            )
            writes = (
                call is not None
                and call.type == "call"
                and function is not None
                and function.type == "attribute"
                and _text(function.child_by_field_name("attribute"), content)
                in PEEWEE_KEY_WRITES | {"insert_many", "replace_many"}
            )
        uses.append(
            PeeweeUse(
                file,
                caller(node),
                model,
                not writes,
                writes,
                attribute.start_point.row + 1,
                attribute.start_point.column,
                field=_text(attribute, content),
            )
        )
    return models, uses


def peewee_table_name(name, legacy=True):
    """peewee's default table name of a model class: the lower-cased name
    with runs of non-word characters made ``_`` (legacy_table_names), else
    its snake case (make_snake_case)."""
    if legacy:
        return re.sub(r"[^\w]+", "_", name.lower())
    name = re.sub(r"(.)([A-Z][a-z]+)", r"\1_\2", name)
    return re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name).lower()


def extract_python_sql(tree, content, file, definitions):
    """SQL that one Python module passes to an execute-style call, in a
    module that imports a database driver, SQLAlchemy or ``django.db``."""
    root = tree.root_node
    imports = _python_imports(root, content)
    aliases = _module_aliases(root, content)
    if not _imports_any(imports, aliases, PYTHON_SQL_MODULES):
        return []
    found = []
    stack = [root]
    while stack:
        node = stack.pop()
        stack.extend(reversed(node.named_children))
        if node.type != "call":
            continue
        function = node.child_by_field_name("function")
        if function is None or function.type != "attribute":
            continue
        if _text(function.child_by_field_name("attribute"), content) not in (
            PYTHON_SQL_METHODS
        ):
            continue
        arguments = node.child_by_field_name("arguments")
        first = (
            next((c for c in arguments.named_children if c.type != "comment"), None)
            if arguments is not None
            else None
        )
        if first is None or first.type == "keyword_argument":
            continue
        text = _python_sql_text(first, content, imports, aliases)
        if text is None:
            continue
        words = re.findall(r"[A-Za-z_]+", _COMMENT_OR_STRING.sub(_blank, text))
        if not _runs_sql(words, text):
            continue  # Not a statement that reads, writes or creates tables.
        # Driver parameter markers (%s, %(name)s) never name a table.
        statement = statement_tables(re.sub(r"%(?:\([^)]*\))?s", "?", text))
        if not statement.names_tables() and PLACEHOLDER in text:
            statement = None
        found.append(
            SqlUse(
                file,
                _innermost(definitions, file, node),
                "python-sql",
                False,
                statement,
                node.start_point.row + 1,
                node.start_point.column,
            )
        )
    return found


# TypeScript and JavaScript: Prisma and TypeORM -----------------------------

PRISMA_READS = {
    "findUnique",
    "findUniqueOrThrow",
    "findFirst",
    "findFirstOrThrow",
    "findMany",
    "count",
    "aggregate",
    "groupBy",
}
PRISMA_WRITES = {
    "create",
    "createMany",
    "createManyAndReturn",
    "update",
    "updateMany",
    "updateManyAndReturn",
    "upsert",
    "delete",
    "deleteMany",
}
_TYPEORM = ("typeorm", "@nestjs/typeorm")


@dataclass(frozen=True)
class PrismaModel:
    file: str
    model: str
    table: str
    explicit: bool  # named by @@map
    line: int
    # Foreign keys this model holds: (referenced table, columns, referenced
    # columns, onDelete), column names as @map gives them.
    foreign_keys: tuple = ()
    # (field, column) of each scalar field the engine's DMMF lists (it
    # leaves out Unsupported and @ignore fields), column as @map gives it.
    columns: tuple = ()
    # (field, related model, fields of this model holding its foreign key)
    # of each relation field.
    links: tuple = ()
    # (name, fields) of compound unique and primary keys.
    compounds: tuple = ()


@dataclass(frozen=True)
class ModelUse:
    """A Prisma client call or TypeORM repository on a model by name."""

    file: str
    caller_id: str | None
    model: str  # Prisma client accessor, or TypeORM entity class name
    reads: bool
    writes: bool
    line: int
    column: int
    # TypeORM: where getRepository or InjectRepository is written (byte
    # column).
    callee_line: int = 0
    callee_column: int = 0
    # Prisma: the client method, and its call expression.
    method: str = ""
    call: object = _field(default=None, compare=False, repr=False)


def prisma_accessor(model):
    """The Prisma Client property of a model: its name, first letter lower."""
    return model[:1].lower() + model[1:]


def _script_string(node, content):
    """A plain (not template) string literal's text, or None."""
    if node is None or node.type != "string":
        return None
    return "".join(
        _text(c, content)
        for c in node.named_children
        if c.type in ("string_fragment", "escape_sequence")
    )


def _script_prefixed(node, content):
    """``\x00name`` for a template string that is one substitution and
    then a literal table name (```${prefix}users```): a name after a prefix
    the code does not fix, for a declared table to resolve
    (data-contracts' ``prefixed_links``); else None."""
    if node is None or node.type != "template_string":
        return None
    parts = [c for c in node.named_children]
    if (
        len(parts) != 2
        or parts[0].type != "template_substitution"
        or parts[1].type != "string_fragment"
    ):
        return None
    literal = _text(parts[1], content)
    return "\x00" + literal if re.fullmatch(r"[A-Za-z_]\w*", literal) else None


def _script_imports(root, content):
    """{local name: (module, imported name)} of top-level named imports."""
    found = {}
    for node in root.named_children:
        if node.type != "import_statement":
            continue
        module = _script_string(node.child_by_field_name("source"), content)
        if module is None:
            continue
        for clause in node.named_children:
            if clause.type != "import_clause":
                continue
            for named in clause.named_children:
                if named.type != "named_imports":
                    continue
                for spec in named.named_children:
                    if spec.type != "import_specifier":
                        continue
                    name = _text(spec.child_by_field_name("name"), content)
                    alias = spec.child_by_field_name("alias")
                    local = _text(alias, content) if alias is not None else name
                    found[local] = (module, name)
    return found


def _call_function(call):
    """The callee expression of a call. tree-sitter-typescript reads
    ``await x.f<T>(...)`` as a call of ``await x.f``; its callee is
    ``x.f``."""
    function = call.child_by_field_name("function")
    if (
        function is not None
        and function.type == "await_expression"
        and call.child_by_field_name("type_arguments") is not None
        and function.named_children
    ):
        return function.named_children[0]
    return function


def _call_parts(call, content):
    """(callee name, receiver node or None, arguments) of a call."""
    function = _call_function(call)
    arguments = call.child_by_field_name("arguments")
    args = [
        a
        for a in (arguments.named_children if arguments else ())
        if a.type != "comment"
    ]
    if function is None:
        return None, None, args
    if function.type == "identifier":
        return _text(function, content), None, args
    if function.type == "member_expression":
        prop = function.child_by_field_name("property")
        return _text(prop, content), function.child_by_field_name("object"), args
    return None, None, args


def extract_typeorm(tree, content, file, definitions):
    """(mappings, uses, children) of one TypeScript or JavaScript file:
    classes decorated with TypeORM's ``@Entity``, the entity classes passed
    to ``getRepository`` or ``@InjectRepository``, and ``@ChildEntity``
    classes."""
    root = tree.root_node
    imports = _script_imports(root, content)
    typeorm = {
        local: name
        for local, (module, name) in imports.items()
        # A deep import (``typeorm/decorator/entity/Entity.js``) exports the
        # same decorator.
        if module in _TYPEORM or module.startswith("typeorm/")
    }
    # A file that does not import typeorm calls none of its API by name: a
    # project's own getRepository is read only through the TypeScript
    # checker (data-contracts.typeorm-scip), never by its name.
    if not typeorm:
        return [], [], []
    mappings, uses, children = [], [], []
    stack = [root]
    while stack:
        node = stack.pop()
        stack.extend(reversed(node.named_children))
        if node.type in ("class_declaration", "abstract_class_declaration"):
            decorators = [c for c in node.named_children if c.type == "decorator"]
            if node.parent is not None and node.parent.type == "export_statement":
                decorators += [
                    c for c in node.parent.named_children if c.type == "decorator"
                ]
            for decorator in decorators:
                call = decorator.named_children[0] if decorator.named_children else None
                if call is None:
                    continue
                if call.type == "identifier":
                    callee, args = _text(call, content), []
                elif call.type == "call_expression":
                    callee, receiver, args = _call_parts(call, content)
                    if receiver is not None:
                        continue
                else:
                    continue
                if typeorm.get(callee) == "ChildEntity":
                    base = _script_base_class(node, content)
                    model_id = _innermost(
                        definitions, file, node.child_by_field_name("name")
                    )
                    if base is not None and model_id is not None:
                        children.append(
                            TypeormChild(
                                file,
                                model_id,
                                _text(node.child_by_field_name("name"), content),
                                base,
                                node.start_point.row + 1,
                                node.start_point.column,
                            )
                        )
                    break
                if typeorm.get(callee) != "Entity":
                    continue
                name = schema = None
                if args:
                    name = _script_string(args[0], content)
                    if args[0].type == "object":
                        for pair in args[0].named_children:
                            if pair.type != "pair":
                                continue
                            key = _text(pair.child_by_field_name("key"), content)
                            if key in ("name", '"name"', "'name'"):
                                name = _script_string(
                                    pair.child_by_field_name("value"), content
                                )
                                if name is None:
                                    name = PLACEHOLDER
                            elif key in ("schema", '"schema"', "'schema'"):
                                # The table is in that schema; one the file
                                # does not fix leaves the table unknown.
                                schema = _script_string(
                                    pair.child_by_field_name("value"), content
                                )
                                if schema is None:
                                    name = PLACEHOLDER
                    elif name is None:
                        name = PLACEHOLDER
                if name == PLACEHOLDER or name == "":
                    break  # A table name the file does not fix.
                entity = _text(node.child_by_field_name("name"), content)
                model_id = _innermost(
                    definitions, file, node.child_by_field_name("name")
                )
                if model_id is None:
                    break
                mappings.append(
                    SaMapping(
                        file,
                        model_id,
                        entity,
                        # Without a name, TypeORM's own naming strategy gives
                        # it (the TypeORM plugin's naming module).
                        (
                            table_key(f"{schema}.{name}" if schema else name)
                            if name
                            else None
                        ),
                        node.start_point.row + 1,
                        node.start_point.column,
                        explicit=bool(name),
                        schema=schema or None,
                    )
                )
                break
        elif node.type == "call_expression":
            callee, receiver, args = _call_parts(node, content)
            injected = callee == "InjectRepository" and typeorm.get(callee) == callee
            if not (injected or callee == "getRepository") or not args:
                continue
            # TypeORM's own getRepository takes the entity alone, and
            # @InjectRepository takes it first.
            if args[0].type != "identifier" or not (injected or len(args) == 1):
                continue
            written = args[0]
            entity = _text(written, content)
            callee_name = _call_function(node)
            if callee_name is not None and callee_name.type == "member_expression":
                callee_name = callee_name.child_by_field_name("property")
            method = _chained_method(node, content)
            reads = method not in _TYPEORM_WRITES
            writes = method not in _TYPEORM_READS
            uses.append(
                ModelUse(
                    file,
                    _innermost(definitions, file, node),
                    entity,
                    reads,
                    writes,
                    node.start_point.row + 1,
                    node.start_point.column,
                    callee_name.start_point.row + 1,
                    callee_name.start_point.column,
                )
            )
    return mappings, uses, children


# scip-typescript symbols of TypeORM's repository and entity manager
# methods: (class, method).
TYPEORM_METHOD_SYMBOL = re.compile(
    r"scip-typescript npm typeorm \S+ .*/"
    r"(Repository|TreeRepository|MongoRepository|EntityManager|MongoEntityManager)"
    r"#(\w+)\(\)\."
)


class OverridingReferences:
    """``references`` where a call to a project method that the index
    records as overriding (or implementing) a library method whose symbol
    ``library`` matches also resolves to that library method: a project
    class extending TypeORM's Repository and overriding ``find`` is called
    as TypeORM's ``find``."""

    def __init__(self, references, library):
        self._references, self._library = references, library

    def __getattr__(self, name):
        return getattr(self._references, name)

    def symbols(self, file, line, column):
        found = self._references.symbols(file, line, column)
        if not found:
            return found
        extra = {
            symbol
            for symbol in getattr(self._references, "implemented", lambda *a: ())(
                file, line, column
            )
            or ()
            if self._library.fullmatch(symbol)
        }
        return tuple(sorted(set(found) | extra)) if extra else found


# scip-typescript symbols of TypeORM's methods that take an entity target
# (a class, an entity schema or the entity's name as text) first.
TYPEORM_TARGET_SYMBOL = re.compile(
    r"scip-typescript npm typeorm \S+ .*[#/]"
    r"(?:getRepository|getTreeRepository|getMongoRepository)\(\)\."
)

_SCRIPT_FUNCTIONS = frozenset(
    {
        "method_definition",
        "function_declaration",
        "function_expression",
        "arrow_function",
        "generator_function_declaration",
    }
)


def typeorm_target_parameters(tree, content, file, definitions):
    """{declaration id: positions} of the functions and methods of one
    TypeScript file that declare a parameter with TypeORM's ``EntityTarget``
    type (imported from typeorm): what they are given there names the
    entity, as it does for TypeORM's own getRepository. Positions count the
    declared parameters from 0."""
    imports = _script_imports(tree.root_node, content)
    local = {
        name
        for name, (module, imported) in imports.items()
        if imported == "EntityTarget"
        and (module in _TYPEORM or module.startswith("typeorm/"))
    }
    if not local:
        return {}
    found = defaultdict(set)
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        stack.extend(node.named_children)
        if node.type not in _SCRIPT_FUNCTIONS:
            continue
        parameters = node.child_by_field_name("parameters")
        if parameters is None:
            continue
        items = [c for c in parameters.named_children if c.type != "comment"]
        for position, item in enumerate(items):
            if item.type not in ("required_parameter", "optional_parameter"):
                continue
            annotation = item.child_by_field_name("type")
            written = (
                annotation.named_children[0]
                if annotation is not None and annotation.named_children
                else None
            )
            if written is not None and written.type == "generic_type":
                written = written.child_by_field_name("name")
            if written is None or written.type != "type_identifier":
                continue
            if _text(written, content) not in local:
                continue
            owner = _innermost(definitions, file, node)
            if owner is not None:
                found[owner].add(position)
    return dict(found)


def typeorm_type_argument(call):
    """The type node of the one type argument written on a call
    (``f<WorkflowEntity>(...)``): None when it has none, False when it has
    several or one that is not a plain or qualified type name."""
    typed = call.child_by_field_name("type_arguments")
    types = (
        [t for t in typed.named_children if t.type != "comment"]
        if typed is not None
        else []
    )
    if not types:
        return None
    if len(types) != 1:
        return False
    written = types[0]
    if written.type == "nested_type_identifier":
        written = written.child_by_field_name("name")
    if written is None or written.type != "type_identifier":
        return False
    return written


@dataclass(frozen=True)
class TypeormCall:
    """A method called on a receiver in a TypeScript or JavaScript file:
    ``receiver.method(args)``, a candidate TypeORM repository call."""

    file: str
    caller_id: str | None
    method: str
    line: int  # where the method's name is written (byte column)
    column: int


def extract_typeorm_calls(tree, content, file, definitions):
    """Every ``receiver.method(...)`` call of one file whose method is one
    of TypeORM's that read or write (_TYPEORM_READS, _TYPEORM_WRITES): the
    candidates a scip-typescript index resolves (typeorm_call_entities)."""
    found = []
    for node in _descendants(tree.root_node, "call_expression"):
        function = node.child_by_field_name("function")
        if function is None or function.type != "member_expression":
            continue
        name = function.child_by_field_name("property")
        if name is None:
            continue
        method = _text(name, content)
        if (
            method not in _TYPEORM_READS
            and method not in _TYPEORM_WRITES
            and method != "createQueryBuilder"
        ):
            continue
        found.append(
            TypeormCall(
                file,
                _innermost(definitions, file, node),
                method,
                name.start_point.row + 1,
                name.start_point.column,
            )
        )
    return found


def typeorm_call_entities(references, trees, call, receiver_entities):
    """(status, parsed entity classes) of a candidate call: status is
    ``no_scip_index``, ``not_typeorm`` (the index resolves the method to no
    TypeORM repository or entity manager method), ``entity_unknown`` or
    ``resolved``. For a repository method the entities are
    ``receiver_entities(call)``: the classes the TypeScript checker gives
    as the receiver type's type arguments (``Repository<E>``, through any
    wrapper's generics). For an entity manager method it is the class the
    first argument names, through the index."""
    called = references.symbols(call.file, call.line, call.column)
    if called is None:
        return "no_scip_index", ()
    owners = {
        m.group(1)
        for m in (TYPEORM_METHOD_SYMBOL.fullmatch(c) for c in called)
        if m is not None and m.group(2) == call.method
    }
    if not owners:
        return "not_typeorm", ()
    content, tree = trees[call.file]
    point = (call.line - 1, call.column)
    name = tree.root_node.descendant_for_point_range(point, point)
    member = name.parent if name is not None else None
    if member is None or member.type != "member_expression":
        return "entity_unknown", ()
    found = set()
    if owners & {"EntityManager", "MongoEntityManager"}:
        found |= _typeorm_argument_entity(references, trees, call.file, member.parent)
    if owners & {"Repository", "TreeRepository", "MongoRepository"}:
        found |= set(receiver_entities(call))
    entities = tuple(sorted(found, key=lambda d: d.id))
    return ("resolved" if entities else "entity_unknown"), entities


# scip-typescript symbols of the methods that start a TypeORM query builder,
# and of the query builder's own methods: (class, method).
_TYPEORM_BUILDER_START = re.compile(
    r"scip-typescript npm typeorm \S+ .*/"
    r"(Repository|TreeRepository|MongoRepository|EntityManager|MongoEntityManager"
    r"|DataSource|Connection|QueryRunner)#createQueryBuilder\(\)\."
)
_TYPEORM_BUILDER_METHOD = re.compile(
    r"scip-typescript npm typeorm \S+ query-builder/.*/(\w*QueryBuilder)#(\w+)\(\)\."
)
# Builder methods that make it a write, and those that name its root table.
_TYPEORM_BUILDER_WRITES = frozenset("insert update delete softDelete restore".split())
_TYPEORM_BUILDER_ROOT = frozenset("from into update".split())


@dataclass(frozen=True)
class TypeormBuilder:
    """A TypeORM query builder resolved through the index: its root table as
    entity classes or a literal table name, and whether it writes."""

    entities: tuple
    table: str | None
    writes: bool
    chain: tuple = ()  # (method, call node) of TypeORM's builder methods


def typeorm_builder(references, trees, call, receiver_entities):
    """(status, TypeormBuilder or None) of a ``createQueryBuilder`` call, as
    typeorm_call_entities: the index must resolve the call to TypeORM's
    createQueryBuilder. The root table is the repository's entity (its
    receiver, as for repository calls), the entity argument of an entity
    manager's or data source's builder, else the entity class or literal
    table name the chain's first ``from``, ``into`` or ``update`` names.
    The builder writes when the chain calls TypeORM's ``insert``,
    ``update``, ``delete``, ``softDelete`` or ``restore``,
    every method resolved through the index; otherwise it reads."""
    called = references.symbols(call.file, call.line, call.column)
    if called is None:
        return "no_scip_index", None
    owners = {
        m.group(1)
        for m in (_TYPEORM_BUILDER_START.fullmatch(c) for c in called)
        if m is not None
    }
    if not owners:
        return "not_typeorm", None
    content, tree = trees[call.file]
    point = (call.line - 1, call.column)
    name = tree.root_node.descendant_for_point_range(point, point)
    member = name.parent if name is not None else None
    if member is None or member.type != "member_expression":
        return "entity_unknown", None
    start = member.parent
    # The chain of builder methods called on the builder, in order.
    chain, node = [], start
    while (
        node.parent is not None
        and node.parent.type == "member_expression"
        and node.parent.child_by_field_name("object") == node
        and node.parent.parent is not None
        and node.parent.parent.type == "call_expression"
    ):
        prop = node.parent.child_by_field_name("property")
        node = node.parent.parent
        if prop is None:
            break
        method = _text(prop, content)
        symbols = references.symbols(
            call.file, prop.start_point.row + 1, prop.start_point.column
        )
        if any(
            (m := _TYPEORM_BUILDER_METHOD.fullmatch(c)) and m.group(2) == method
            for c in symbols or ()
        ):
            chain.append((method, node))
    if any(method == "relation" for method, _ in chain):
        # A relation builder writes the related side (its foreign key, or a
        # many-to-many junction table), not the root: left unread
        # (relation_builders).
        return "relation_builders", None
    writes = any(method in _TYPEORM_BUILDER_WRITES for method, _ in chain)
    found = set()
    if owners & {"Repository", "TreeRepository", "MongoRepository"}:
        found |= set(receiver_entities(call))
    if not found and owners & {
        "EntityManager",
        "MongoEntityManager",
        "DataSource",
        "Connection",
    }:
        found |= _typeorm_argument_entity(references, trees, call.file, start)
    table = None
    if not found:
        root = next((c for m, c in chain if m in _TYPEORM_BUILDER_ROOT), None)
        if root is not None:
            found |= _typeorm_argument_entity(references, trees, call.file, root)
            if not found:
                table = _typeorm_literal_table(root, content)
        # A name the chain declares as a common table expression is no
        # table (``addCommonTableExpression(qb, "_variants")``).
        declared = {
            _typeorm_literal_table(c, content, 1)
            for m, c in chain
            if m == "addCommonTableExpression"
        }
        if table in declared:
            table = None
    entities = tuple(sorted(found, key=lambda d: d.id))
    if not entities and table is None:
        return "entity_unknown", None
    return "resolved", TypeormBuilder(entities, table, writes, tuple(chain))


def _typeorm_literal_table(call, content, position=0):
    """The table name a builder method's argument at ``position`` writes as a
    string literal (``from("albums_assets_assets", "a")``), else None."""
    arguments = call.child_by_field_name("arguments")
    given = [
        a
        for a in (arguments.named_children if arguments else ())
        if a.type != "comment"
    ]
    first = given[position] if len(given) > position else None
    if first is None or first.type != "string":
        return None
    return _script_string(first, content)


def _typeorm_argument_entity(references, trees, file, call):
    """Classes the first argument of a call names, through the index."""
    arguments = call.child_by_field_name("arguments") if call is not None else None
    first = next(
        (
            a
            for a in (arguments.named_children if arguments else ())
            if a.type != "comment"
        ),
        None,
    )
    if first is None or first.type != "identifier":
        return set()
    content = trees[file][0]
    declared = references.declarations(
        file, first.start_point.row + 1, first.start_point.column, _text(first, content)
    )
    return {d for d in declared or () if d.kind == "Class"}


@dataclass(frozen=True)
class TypeormChild:
    """A class decorated with TypeORM's ``@ChildEntity``: a single-table
    inheritance child stored in its root entity's table."""

    file: str
    model_id: str
    name: str
    base: str  # the class it extends, by name
    line: int
    column: int


# TypeORM's property decorators that map a property to a column of its
# entity's table, and the relations that hold a foreign key column.
_TYPEORM_COLUMNS = frozenset(
    {
        "Column",
        "PrimaryColumn",
        "PrimaryGeneratedColumn",
        "CreateDateColumn",
        "UpdateDateColumn",
        "DeleteDateColumn",
        "VersionColumn",
        "ObjectIdColumn",
        "ViewColumn",
    }
)
_TYPEORM_PRIMARY = frozenset(
    {"PrimaryColumn", "PrimaryGeneratedColumn", "ObjectIdColumn"}
)
_TYPEORM_OWNING = frozenset({"ManyToOne", "OneToOne"})
_TYPEORM_RELATIONS = frozenset({"ManyToOne", "OneToOne", "OneToMany", "ManyToMany"})


@dataclass(frozen=True)
class TypeormProperty:
    """A property of a class in a file importing typeorm, by its
    decorators: a column (``kind`` "column" or "primary", ``custom`` the
    name its options give), or a relation (``kind`` "relation", ``target``
    the related class's name, ``custom`` and ``referenced`` its
    @JoinColumn's name and referencedColumnName; ``owning`` when it holds a
    foreign key: a ManyToOne, or a OneToOne with a @JoinColumn; ``eager``
    when its options load it with every find of the entity)."""

    name: str
    kind: str
    custom: str | None
    line: int
    column: int
    target: str | None = None
    owning: bool = False
    referenced: str | None = None
    eager: bool = False


@dataclass(frozen=True)
class TypeormClass:
    file: str
    name: str
    base: str | None
    properties: tuple
    # False where a column's name or an embedded column is not fixed in
    # the file (a name from a variable, @Column(() => Embedded)).
    complete: bool
    line: int


def _typeorm_options(args, content):
    """The object literal of a decorator's options: its first object
    argument (``@Column("varchar", { name })`` or ``@Column({ name })``)."""
    return next((a for a in args if a.type == "object"), None)


def _typeorm_option(options, key, content):
    """(found, value): a string option of a decorator's options object;
    found True with value None when it is written but not a string."""
    if options is None:
        return False, None
    for pair in options.named_children:
        if pair.type != "pair":
            continue
        name = pair.child_by_field_name("key")
        if name is None or _text(name, content).strip("\"'") != key:
            continue
        return True, _script_string(pair.child_by_field_name("value"), content)
    return False, None


def _typeorm_flag(options, key, content):
    """Whether a decorator's options object sets ``key`` to ``true``."""
    for pair in () if options is None else options.named_children:
        if pair.type != "pair":
            continue
        name = pair.child_by_field_name("key")
        value = pair.child_by_field_name("value")
        if (
            name is not None
            and _text(name, content).strip("\"'") == key
            and value is not None
            and value.type == "true"
        ):
            return True
    return False


def extract_typeorm_classes(tree, content, file):
    """The ``TypeormClass`` of each class of a file importing typeorm that
    has a property decorated with one of its column or relation
    decorators: entities, and the base classes entities extend."""
    root = tree.root_node
    imports = _script_imports(root, content)
    typeorm = {
        local: name
        for local, (module, name) in imports.items()
        if module in _TYPEORM or module.startswith("typeorm/")
    }
    if not typeorm:
        return []
    found = []
    for node in [
        *_descendants(root, "class_declaration"),
        *_descendants(root, "abstract_class_declaration"),
    ]:
        body = node.child_by_field_name("body")
        name = node.child_by_field_name("name")
        if body is None or name is None:
            continue
        properties, complete = [], True
        for member in body.named_children:
            if member.type != "public_field_definition":
                continue
            key = member.child_by_field_name("name")
            if key is None or key.type != "property_identifier":
                continue
            decorators = {}
            for decorator in member.named_children:
                if decorator.type != "decorator" or not decorator.named_children:
                    continue
                call = decorator.named_children[0]
                if call.type == "identifier":
                    callee, args = _text(call, content), []
                elif call.type == "call_expression":
                    callee, receiver, args = _call_parts(call, content)
                    if receiver is not None:
                        continue
                else:
                    continue
                if callee in typeorm:
                    decorators[typeorm[callee]] = args
            columns = _TYPEORM_COLUMNS & set(decorators)
            relations = _TYPEORM_RELATIONS & set(decorators)
            at = (key.start_point.row + 1, key.start_point.column)
            prop = _text(key, content)
            if columns:
                kind = next(iter(columns))
                args = decorators[kind]
                if args and args[0].type in ("arrow_function", "function_expression"):
                    # An embedded entity's columns: not read here.
                    complete = False
                    continue
                written, custom = _typeorm_option(
                    _typeorm_options(args, content), "name", content
                )
                if written and custom is None:
                    complete = False
                    continue
                properties.append(
                    TypeormProperty(
                        prop,
                        "primary" if kind in _TYPEORM_PRIMARY else "column",
                        custom,
                        *at,
                    )
                )
            elif relations:
                kind = next(iter(relations))
                args = decorators[kind]
                target = None
                if args and args[0].type == "arrow_function":
                    body_node = args[0].child_by_field_name("body")
                    if body_node is not None and body_node.type == "identifier":
                        target = _text(body_node, content)
                elif args and args[0].type == "string":
                    target = _script_string(args[0], content)
                join = decorators.get("JoinColumn")
                owning = kind == "ManyToOne" or (
                    kind == "OneToOne" and "JoinColumn" in decorators
                )
                custom = referenced = None
                if join is not None:
                    options = _typeorm_options(join, content)
                    written, custom = _typeorm_option(options, "name", content)
                    if written and custom is None:
                        complete = False
                    written, referenced = _typeorm_option(
                        options, "referencedColumnName", content
                    )
                    if written and referenced is None:
                        complete = False
                    if join and join[0].type == "array":
                        # Several join columns: not read here.
                        complete = False
                        continue
                properties.append(
                    TypeormProperty(
                        prop,
                        "relation",
                        custom,
                        *at,
                        target=target,
                        owning=owning,
                        referenced=referenced,
                        eager=_typeorm_flag(
                            _typeorm_options(args[1:], content), "eager", content
                        ),
                    )
                )
        if properties or _script_base_class(node, content):
            found.append(
                TypeormClass(
                    file,
                    _text(name, content),
                    _script_base_class(node, content),
                    tuple(properties),
                    complete,
                    node.start_point.row + 1,
                )
            )
    return found


def _script_base_class(node, content):
    """The name a class declaration extends, when it is a plain name."""
    for heritage in node.named_children:
        if heritage.type != "class_heritage":
            continue
        for clause in heritage.named_children:
            if clause.type != "extends_clause":
                continue
            value = clause.child_by_field_name("value")
            if value is not None and value.type == "identifier":
                return _text(value, content)
    return None


# TypeORM 0.3 Repository methods that only read or only write. Any other
# method, or a repository that is not called directly, reads and writes.
_TYPEORM_READS = frozenset(
    "find findBy findOne findOneBy findOneOrFail findOneByOrFail findAndCount "
    "findAndCountBy findByIds count countBy exist exists existsBy sum average "
    "minimum maximum".split()
)
_TYPEORM_WRITES = frozenset(
    "save insert update upsert delete remove softDelete softRemove restore "
    "recover increment decrement clear".split()
)


# Keys of TypeORM's find options whose objects name columns read, not set.
_TYPEORM_READ_OPTIONS = frozenset(
    "where order select relations relationLoadStrategy loadRelationIds "
    "lock withDeleted cache comment".split()
)
_TYPEORM_SETTERS = frozenset("create save insert upsert merge preload update".split())
_KEY_NODES = frozenset(
    {"property_identifier", "shorthand_property_identifier", "string_fragment"}
)


def typeorm_key_access(
    tree, content, line, column, typeorm_method=None, annotation=None, parameter=None
):
    """Whether the object key or destructured name at 1-based ``line`` and
    0-based ``column`` sets ("write") or reads ("read") the property it
    names, or None when the site is not such a key.

    A key reads in a destructuring pattern, under one of TypeORM's find
    options (``where``, ``order``, ``select``...), in an object a type
    annotation, ``as`` or ``satisfies`` gives one of TypeORM's read option
    types, and in the argument of a project function whose parameter has
    such a type. In the arguments of a TypeORM repository or entity
    manager method, it reads unless the method sets values (``save``,
    ``create``, ``update``'s second argument...). Any other object key
    sets the property of the value it builds.

    The callbacks are the index's: ``typeorm_method(name node)`` the TypeORM
    class (Repository, EntityManager...) a called method is of, else None; ``annotation(type node)`` "read", "write"
    or None for a type TypeORM gives (FindOptions* and Find*Options read,
    DeepPartial and QueryDeepPartialEntity write); ``parameter(name node,
    index)`` the same for the declared type of that parameter of the
    function called."""
    node = tree.root_node.descendant_for_point_range(
        (line - 1, column), (line - 1, column)
    )
    if node is None:
        return None
    if node.type == "shorthand_property_identifier_pattern":
        return "read"
    if node.type == "string_fragment":
        node = node.parent
    if node is None or node.type not in (_KEY_NODES | {"string"}):
        return None
    parent = node.parent
    if node.type == "shorthand_property_identifier" and parent.type == "object":
        current = parent
    elif (
        parent is not None
        and parent.type == "pair"
        and parent.child_by_field_name("key") == node
    ):
        current = parent.parent
    elif parent is not None and parent.type == "pair_pattern":
        return "read"
    else:
        return None

    def typed(type_node):
        if annotation is None or type_node is None:
            return None
        if type_node.type == "type_annotation" and type_node.named_children:
            type_node = type_node.named_children[0]
        if type_node.type == "generic_type":
            type_node = type_node.child_by_field_name("name")
        if type_node is not None and type_node.type == "nested_type_identifier":
            type_node = type_node.named_children[-1]
        if type_node is None or type_node.type != "type_identifier":
            return None
        return annotation(type_node)

    while current is not None:
        up = current.parent
        if up is None:
            break
        if up.type == "pair":
            key = up.child_by_field_name("key")
            name = (
                content[key.start_byte : key.end_byte]
                .decode("utf-8", "replace")
                .strip("'\"`")
            )
            if name in _TYPEORM_READ_OPTIONS:
                return "read"
            current = up.parent
            continue
        if up.type in ("as_expression", "satisfies_expression"):
            kind = typed(up.named_children[-1] if up.named_children else None)
            if kind is not None:
                return kind
            current = up
            continue
        if up.type in ("array", "parenthesized_expression", "spread_element", "object"):
            current = up
            continue
        if up.type == "variable_declarator":
            kind = typed(up.child_by_field_name("type"))
            if kind is not None:
                return kind
            break
        if up.type == "arguments":
            call = up.parent
            function = call.child_by_field_name("function") if call else None
            index = [c for c in up.named_children if c.type != "comment"].index(current)
            name = function
            if function is not None and function.type == "member_expression":
                name = function.child_by_field_name("property")
            if name is None:
                break
            method = content[name.start_byte : name.end_byte].decode("utf-8", "replace")
            owner = "Repository" if typeorm_method is None else typeorm_method(name)
            if owner:
                if owner in ("EntityManager", "MongoEntityManager"):
                    index -= 1  # the entity comes first
                if method == "update" and index == 0:
                    return "read"
                if method in _TYPEORM_SETTERS:
                    return "write"
                if method in _TYPEORM_READS or method in _TYPEORM_WRITES:
                    return "read"
                break
            kind = parameter(name, index) if parameter is not None else None
            if kind is not None:
                return kind
            break
        break
    return "write"


def _chained_method(call, content):
    """The method called on a call's result, as ``save`` in
    ``getRepository(X).save(y)`` (through an ``await``), else None."""
    parent = call.parent
    if parent is None or parent.type != "member_expression":
        return None
    outer = parent.parent
    if outer is None or outer.type != "call_expression":
        return None
    if outer.child_by_field_name("function") != parent:
        return None
    name = parent.child_by_field_name("property")
    return _text(name, content) if name is not None else None


def extract_prisma_client(tree, content, file, definitions, accessors):
    """Prisma Client calls ``<client>.<model>.<method>(...)`` whose model
    property is one of ``accessors`` and whose method reads or writes."""
    found = []
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        stack.extend(reversed(node.named_children))
        if node.type != "call_expression":
            continue
        method, receiver, _ = _call_parts(node, content)
        if (
            receiver is None
            or receiver.type != "member_expression"
            or method not in PRISMA_READS | PRISMA_WRITES
        ):
            continue
        accessor = _text(receiver.child_by_field_name("property"), content)
        if accessor not in accessors:
            continue
        found.append(
            ModelUse(
                file,
                _innermost(definitions, file, node),
                accessor,
                method in PRISMA_READS,
                method in PRISMA_WRITES,
                node.start_point.row + 1,
                node.start_point.column,
                method=method,
                call=node,
            )
        )
    return found


# The query argument keys Prisma Client takes, by what their values are.
_PRISMA_FILTERS = {"where", "having", "cursor"}
_PRISMA_WRITES = {"data", "create", "update"}
_PRISMA_FIELD_LISTS = {"distinct", "by"}
_PRISMA_AGGREGATES = {"_count", "_avg", "_sum", "_min", "_max"}
_PRISMA_IGNORED = {"take", "skip", "skipDuplicates", "relationLoadStrategy"}
_PRISMA_LOGICAL = {"AND", "OR", "NOT"}
_PRISMA_RELATION_FILTERS = {"some", "every", "none", "is", "isNot"}
# Methods whose result is not rows of the model: a count, or an aggregate.
_PRISMA_NO_ROWS = {
    "count",
    "aggregate",
    "groupBy",
    "createMany",
    "updateMany",
    "deleteMany",
}


@dataclass
class PrismaColumns:
    """The fields a Prisma Client call names: ``uses`` are (model, field,
    writes, line, column); ``complete`` is False where an argument is not an
    object literal, or names a key that is neither Prisma Client's nor a
    field; ``rows`` is True when the call returns rows of the model whose
    fields are not all named (no ``select``, or an ``include``)."""

    uses: list = _field(default_factory=list)
    complete: bool = True
    rows: bool = False
    # (line, column) of the arguments written whole: an entity object (a
    # variable, a call's result) saved or given to update, whose every
    # column the call may write.
    whole: set = _field(default_factory=set)
    # (line, column) of the uses that pick rows (a WhereInput's fields,
    # and a relation filter's keys).
    filtering: set = _field(default_factory=set)
    # (relation path, related model, line, column) of each relation a
    # select or include returns rows of.
    loads: list = _field(default_factory=list)


def prisma_columns(call, content, method, model, models):
    """The ``PrismaColumns`` of a Prisma Client call on ``model`` (a
    ``PrismaModel``); ``models`` gives a related model by name. Prisma
    Client types every argument by the model's fields (its WhereInput,
    Select, CreateInput, ...), which scip-typescript records as local
    object-literal keys, not as references; the keys are read against the
    model's fields in Prisma's own DMMF."""
    found = PrismaColumns()
    arguments = _call_parts(call, content)[2]
    if not arguments:
        found.rows = method not in _PRISMA_NO_ROWS
        return found
    _prisma_arguments(arguments[0], content, model, models, found, True, method)
    return found


def _prisma_object(node):
    while node is not None and node.type in (
        "parenthesized_expression",
        "as_expression",
        "satisfies_expression",
    ):
        node = node.named_children[0] if node.named_children else None
    return node


def _prisma_alternatives(node):
    """The values an argument may be: both branches of a conditional, none
    for undefined or null, else the node itself."""
    node = _prisma_object(node)
    if node is None or node.type in ("undefined", "null"):
        return []
    if node.type == "identifier" and node.text == b"undefined":
        return []
    if node.type == "ternary_expression":
        return _prisma_alternatives(
            node.child_by_field_name("consequence")
        ) + _prisma_alternatives(node.child_by_field_name("alternative"))
    if (
        node.type == "binary_expression"
        and node.child_by_field_name("operator") is not None
        and node.child_by_field_name("operator").type == "&&"
    ):
        # ``...(cond && { key })``: the object, or nothing.
        return _prisma_alternatives(node.child_by_field_name("right"))
    return [node]


def _prisma_pairs(node, content, found):
    """(key, line, column, value node) of the properties of an object
    literal (of each, for a conditional), spread object literals included;
    marks ``found`` incomplete for anything else."""
    pairs = []
    for node in _prisma_alternatives(node):
        if node.type != "object":
            found.complete = False
            continue
        for item in node.named_children:
            if item.type == "comment":
                continue
            if item.type == "spread_element":
                spread = item.named_children[0] if item.named_children else None
                pairs.extend(_prisma_pairs(spread, content, found))
                continue
            key = item.child_by_field_name("key") if item.type == "pair" else None
            if item.type == "shorthand_property_identifier":
                key = item
            if key is None or key.type not in (
                "property_identifier",
                "shorthand_property_identifier",
                "string",
            ):
                found.complete = False
                continue
            name = (
                _script_string(key, content)
                if key.type == "string"
                else _text(key, content)
            )
            if name is None:
                found.complete = False
                continue
            # A shorthand property's value is the variable it names, which
            # is not an object literal read here.
            value = item.child_by_field_name("value") if item.type == "pair" else item
            pairs.append((name, key.start_point.row + 1, key.start_point.column, value))
    return pairs


def _prisma_returned(function):
    """The values an arrow or function expression returns: its expression
    body, or its block's return statements (not nested functions')."""
    body = function.child_by_field_name("body")
    if body is None:
        return []
    if body.type != "statement_block":
        return [body]
    found, stack = [], list(body.named_children)
    while stack:
        node = stack.pop()
        if node.type in _FUNCTION_NODES:
            continue
        if node.type == "return_statement":
            found.extend(node.named_children[:1])
            continue
        stack.extend(node.named_children)
    return found


_FUNCTION_NODES = {
    "arrow_function",
    "function_expression",
    "function_declaration",
    "method_definition",
}


def _prisma_items(node, found):
    """The elements of an array literal, the objects a ``.map`` callback
    returns, or the node itself (each, for a conditional)."""
    items = []
    for node in _prisma_alternatives(node):
        if node.type == "array":
            for element in node.named_children:
                if element.type == "comment":
                    continue
                if element.type == "spread_element":
                    found.complete = False
                    continue
                items.append(element)
            continue
        if node.type == "call_expression":
            function = node.child_by_field_name("function")
            arguments = node.child_by_field_name("arguments")
            callback = (
                arguments.named_children[0]
                if arguments is not None and arguments.named_children
                else None
            )
            if (
                function is not None
                and function.type == "member_expression"
                and (function.child_by_field_name("property").text or b"")
                in (b"map", b"flatMap")
                and callback is not None
                and callback.type in ("arrow_function", "function_expression")
            ):
                items.extend(_prisma_returned(callback))
                continue
        items.append(node)
    return items


@dataclass
class TypeormColumns:
    """The entity properties a TypeORM repository call's arguments name:
    ``uses`` are (entity, property, writes, line, column); ``complete`` is
    False where an argument is not an object literal or names a key that is
    neither one of TypeORM's find options nor a property; ``rows`` is True
    when the call returns rows of the entity without a ``select``."""

    uses: list = _field(default_factory=list)
    complete: bool = True
    rows: bool = False
    # (line, column) of the arguments written whole: an entity object (a
    # variable, a call's result) saved or given to update, whose every
    # column the call may write.
    whole: set = _field(default_factory=set)
    # (relation path, line, column) of each relation a find's ``relations``
    # option loads (``("author", "profile")`` for ``"author.profile"``).
    loads: list = _field(default_factory=list)
    # False when the find turns off its entity's eager relations
    # (``loadEagerRelations: false``).
    eager: bool = True


# Find options that name no column.
_TYPEORM_OPTIONS_IGNORED = frozenset(
    "relations take skip cache withDeleted lock loadEagerRelations "
    "relationLoadStrategy comment transaction loadRelationIds".split()
)
_TYPEORM_OPTION_METHODS = frozenset(
    "find findOne findOneOrFail findAndCount count exist exists".split()
)
_TYPEORM_WHERE_METHODS = frozenset(
    "findBy findOneBy findOneByOrFail findAndCountBy countBy existsBy exist "
    "delete softDelete restore".split()
)
_TYPEORM_ROW_METHODS = frozenset(
    "find findOne findOneOrFail findAndCount findBy findOneBy findOneByOrFail "
    "findAndCountBy".split()
)
_TYPEORM_FIELD_METHODS = frozenset("sum average minimum maximum".split())


# Values that stand for a whole entity object: a variable, a property, an
# element.
_WHOLE_VALUES = frozenset({"identifier", "member_expression", "subscript_expression"})


def typeorm_columns(call, content, method, entity, entities, manager=False, chain=()):
    """The ``TypeormColumns`` of a TypeORM repository ``call`` (a
    call_expression) of ``method`` on ``entity``; ``entities`` maps an
    entity to {property: (column or None, related entity or None)}, a
    relation's column being its foreign key's when it holds one.
    scip-typescript does not resolve the keys of TypeORM's mapped option
    types (FindOptionsWhere, FindOptionsSelect, FindOptionsOrder) to the
    entity's properties, so they are read against the entity's own
    metadata, by the argument shapes of TypeORM's Repository API; an
    EntityManager call (``manager``) takes the entity first."""
    found = TypeormColumns()
    arguments = call.child_by_field_name("arguments") if call is not None else None
    args = [
        a
        for a in (arguments.named_children if arguments else [])
        if a.type != "comment"
    ]
    if manager:
        args = args[1:]

    def use(ent, name, writes, line, column):
        column_of, _ = entities.get(ent, {}).get(name, (None, None))
        if column_of is not None:
            found.uses.append((ent, name, writes, line, column))

    def where(node, ent):
        for item in _prisma_items(node, found):
            for name, line, column, value in _prisma_pairs(item, content, found):
                fields = entities.get(ent, {})
                if name not in fields:
                    found.complete = False
                    continue
                use(ent, name, False, line, column)
                related = fields[name][1]
                value = _prisma_object(value)
                if related is not None and value is not None and value.type == "object":
                    where(value, related)

    def select(node, ent):
        for item in _prisma_alternatives(node):
            if item.type == "array":
                for element in item.named_children:
                    name = (
                        _script_string(element, content)
                        if element.type == "string"
                        else None
                    )
                    if name is None or name not in entities.get(ent, {}):
                        found.complete = False
                        continue
                    use(
                        ent,
                        name,
                        False,
                        element.start_point.row + 1,
                        element.start_point.column + 1,
                    )
                continue
            for name, line, column, value in _prisma_pairs(item, content, found):
                fields = entities.get(ent, {})
                if name not in fields:
                    found.complete = False
                    continue
                use(ent, name, False, line, column)
                related = fields[name][1]
                value = _prisma_object(value)
                if related is not None:
                    if value is not None and value.type == "object":
                        select(value, related)
                    else:
                        found.complete = False

    def order(node, ent):
        for name, line, column, value in _prisma_pairs(node, content, found):
            fields = entities.get(ent, {})
            if name not in fields:
                found.complete = False
                continue
            use(ent, name, False, line, column)
            related = fields[name][1]
            value = _prisma_object(value)
            if related is not None and value is not None and value.type == "object":
                order(value, related)

    def whole(node, ent):
        # An entity object the code built elsewhere: TypeORM writes every
        # column it maps (an insert writes them all; an update, the ones
        # that changed, which the code here does not show).
        line, column = node.start_point.row + 1, node.start_point.column + 1
        found.whole.add((line, column))
        for name, (column_of, _) in sorted(entities.get(ent, {}).items()):
            if column_of is not None:
                found.uses.append((ent, name, True, line, column))

    def values(node, ent):
        for item in _prisma_items(node, found):
            item = _prisma_object(item)
            if item is not None and item.type == "await_expression":
                item = _prisma_object(item.named_children[0])
            if item is not None and item.type == "object":
                for part in item.named_children:
                    if part.type != "spread_element" or not part.named_children:
                        continue
                    spread = _prisma_object(part.named_children[0])
                    if spread is not None and spread.type in _WHOLE_VALUES:
                        # ``{...instance, phase}``: all the instance's.
                        whole(spread, ent)
            if item is not None and (
                item.type in _WHOLE_VALUES
                or (
                    item.type == "call_expression"
                    and not (
                        (item.child_by_field_name("function") or item).type
                        == "member_expression"
                        and item.child_by_field_name("function")
                        .child_by_field_name("property")
                        .text
                        == b"create"
                    )
                )
            ):
                whole(item, ent)
                continue
            if (
                item is not None
                and item.type == "call_expression"
                and (item.child_by_field_name("function") or item).type
                == "member_expression"
                and item.child_by_field_name("function")
                .child_by_field_name("property")
                .text
                == b"create"
            ):
                inner = item.child_by_field_name("arguments")
                inner = [a for a in inner.named_children if a.type != "comment"]
                if len(inner) == 1:
                    values(inner[0], ent)
                else:
                    found.complete = False
                continue
            for name, line, column, _ in _prisma_pairs(item, content, found):
                if name not in entities.get(ent, {}):
                    found.complete = False
                    continue
                # A relation sets the foreign key it holds; what its object
                # gives the related entity is written only by a cascade.
                use(ent, name, True, line, column)

    def relations(node, ent, path=()):
        # Joining a relation reads the foreign key the entity holds, and
        # loads the related rows; a string array names relations too, a
        # dotted name a relation of a relation.
        for item in _prisma_alternatives(node):
            if item.type == "array":
                for element in item.named_children:
                    name = (
                        _script_string(element, content)
                        if element.type == "string"
                        else None
                    )
                    if name is None:
                        found.complete = False
                        continue
                    at = ent
                    line = element.start_point.row + 1
                    column = element.start_point.column + 1
                    for step in name.split("."):
                        fields = entities.get(at, {})
                        if step not in fields or fields[step][1] is None:
                            break
                        use(at, step, False, line, column)
                        at = fields[step][1]
                    found.loads.append((tuple(name.split(".")), line, column))
                continue
            for name, line, column, value in _prisma_pairs(item, content, found):
                fields = entities.get(ent, {})
                if name not in fields or fields[name][1] is None:
                    continue
                use(ent, name, False, line, column)
                value = _prisma_object(value)
                if value is not None and value.type == "false":
                    continue
                found.loads.append(((*path, name), line, column))
                if value is not None and value.type == "object":
                    relations(value, fields[name][1], (*path, name))

    def options(node):
        selected = False
        for name, line, column, value in _prisma_pairs(node, content, found):
            if name == "where":
                where(value, entity)
            elif name == "select":
                selected = True
                select(value, entity)
            elif name == "order":
                order(value, entity)
            elif name == "relations":
                relations(value, entity)
            elif name == "loadEagerRelations":
                found.eager = _prisma_object(value) is None or (
                    _prisma_object(value).type != "false"
                )
            elif name not in _TYPEORM_OPTIONS_IGNORED:
                found.complete = False
        return selected

    def field(node, writes):
        name = _script_string(node, content) if node.type == "string" else None
        if name is None or name not in entities.get(entity, {}):
            found.complete = False
            return
        use(entity, name, writes, node.start_point.row + 1, node.start_point.column + 1)

    selected = False
    if method == "builder":
        # A query builder's values() and set() objects write; an object
        # given to where() and its kin reads; SQL text is not read here.
        for name, node in chain:
            inner = node.child_by_field_name("arguments")
            first = next(
                (
                    a
                    for a in (inner.named_children if inner else ())
                    if a.type != "comment"
                ),
                None,
            )
            if first is None:
                continue
            if name in ("values", "set"):
                values(first, entity)
            elif name in ("where", "andWhere", "orWhere"):
                alternatives = _prisma_alternatives(first)
                if alternatives and all(
                    a.type in ("object", "array") for a in alternatives
                ):
                    where(first, entity)
                else:
                    found.complete = False
        found.rows = False
        return found
    if method in _TYPEORM_OPTION_METHODS and method not in ("exist",):
        if args:
            selected = options(args[0])
    elif method in _TYPEORM_WHERE_METHODS:
        if args:
            where(args[0], entity)
        else:
            found.complete = False
    elif method in _TYPEORM_FIELD_METHODS:
        if args:
            field(args[0], False)
        if len(args) > 1:
            where(args[1], entity)
    elif method in ("increment", "decrement"):
        if len(args) >= 2:
            where(args[0], entity)
            field(args[1], True)
        else:
            found.complete = False
    elif method == "update":
        if len(args) == 2:
            where(args[0], entity)
            values(args[1], entity)
        else:
            found.complete = False
    elif method in ("save", "insert", "upsert"):
        if args:
            values(args[0], entity)
        if method == "upsert" and len(args) > 1:
            paths = _prisma_object(args[1])
            if paths is not None and paths.type == "array":
                for element in paths.named_children:
                    field(element, False)
            else:
                found.complete = False
        elif method != "upsert" and len(args) > 1:
            pass  # SaveOptions / no further argument names a column
    else:
        found.complete = False
    found.rows = method in _TYPEORM_ROW_METHODS and not selected
    return found


def prisma_typed_inputs(tree):
    """(line, column, name, value node, binding) of each object a Prisma
    Client input type is written for outside a call: ``const where:
    Prisma.UserWhereInput = {...}``, what a function declared to return one
    returns, ``{...} satisfies Prisma.UserWhereInput`` and
    ``Prisma.validator<Prisma.UserWhereInput>()({...})``. Line and column
    are the type name's (``UserWhereInput``), for the index to resolve;
    binding is (line, column) of a declared variable's name, else None."""
    found = []

    def named(node):
        if node is None:
            return []
        if node.type == "nested_type_identifier":
            name = node.named_children[-1]
            return [name] if name.type == "type_identifier" else []
        if node.type in (
            "type_annotation",
            "union_type",
            "type_arguments",
            "array_type",
        ):
            return [n for c in node.named_children for n in named(c)]
        return []

    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        stack.extend(node.named_children)
        pairs = []
        binding = None
        if node.type == "variable_declarator":
            pairs = [
                (name, node.child_by_field_name("value"))
                for name in named(node.child_by_field_name("type"))
            ]
            target = node.child_by_field_name("name")
            if target is not None and target.type == "identifier":
                binding = (target.start_point.row + 1, target.start_point.column)
        elif node.type in _FUNCTION_NODES:
            # A function declared to return an input type: what it returns.
            pairs = [
                (name, value)
                for name in named(node.child_by_field_name("return_type"))
                for value in _prisma_returned(node)
            ]
        elif node.type == "satisfies_expression" and len(node.named_children) == 2:
            pairs = [
                (name, node.named_children[0]) for name in named(node.named_children[1])
            ]
        elif node.type == "call_expression":
            inner = node.child_by_field_name("function")
            arguments = node.child_by_field_name("arguments")
            if (
                inner is not None
                and inner.type == "call_expression"
                and arguments is not None
                and arguments.named_children
            ):
                function = inner.child_by_field_name("function")
                if (
                    function is not None
                    and function.type == "member_expression"
                    and function.child_by_field_name("property").text == b"validator"
                ):
                    pairs = [
                        (name, arguments.named_children[0])
                        for name in named(inner.child_by_field_name("type_arguments"))
                    ]
        for name, value in pairs:
            found.append(
                (
                    name.start_point.row + 1,
                    name.start_point.column,
                    name.text.decode(),
                    value,
                    binding,
                )
            )
    return found


def prisma_assignments(tree, content):
    """(variable line, column, key or None, key line, column, value node)
    of each assignment to a variable (``where = {...}``) or to one of its
    properties (``where.name = {...}``)."""
    found = []
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        stack.extend(node.named_children)
        if node.type != "assignment_expression":
            continue
        left = node.child_by_field_name("left")
        value = node.child_by_field_name("right")
        if left is None or value is None:
            continue
        if left.type == "identifier":
            found.append(
                (left.start_point.row + 1, left.start_point.column, None, 0, 0, value)
            )
        elif left.type == "member_expression":
            target = left.child_by_field_name("object")
            key = left.child_by_field_name("property")
            if (
                target is not None
                and target.type == "identifier"
                and key is not None
                and key.type == "property_identifier"
            ):
                found.append(
                    (
                        target.start_point.row + 1,
                        target.start_point.column,
                        _text(key, content),
                        key.start_point.row + 1,
                        key.start_point.column,
                        value,
                    )
                )
    return found


# What a Prisma Client input type's object holds, by its name's suffix.
PRISMA_INPUT_KINDS = {
    "WhereInput": "where",
    "WhereUniqueInput": "where",
    "Select": "select",
    "Include": "include",
    "OrderByWithRelationInput": "order",
    "CreateInput": "write",
    "UncheckedCreateInput": "write",
    "UpdateInput": "write",
    "UncheckedUpdateInput": "write",
    "CreateManyInput": "write",
    "UpdateManyMutationInput": "write",
    "UncheckedUpdateManyInput": "write",
}


def prisma_input_columns(kind, value, content, model, models, key=None):
    """The ``PrismaColumns`` of an object written for one of Prisma
    Client's input types (``PRISMA_INPUT_KINDS``) of ``model``; with
    ``key`` ((name, line, column)), ``value`` is that one property's."""
    found = PrismaColumns()
    if key is not None:
        pairs = [(*key, value)]
        if kind == "where":
            _prisma_filter(None, content, model, models, found, pairs)
        elif kind == "write":
            _prisma_write(None, content, model, models, found, pairs)
        else:
            found.complete = False
        return found
    for item in _prisma_items(value, found):
        if kind == "where":
            _prisma_filter(item, content, model, models, found)
        elif kind == "select":
            _prisma_select(item, content, model, models, found, True)
        elif kind == "include":
            _prisma_select(item, content, model, models, found, True, True)
        elif kind == "order":
            _prisma_order(item, content, model, models, found)
        else:
            _prisma_write(item, content, model, models, found)
    return found


def _prisma_arguments(node, content, model, models, found, root, method=""):
    """A query argument object (the call's, or a relation's in a select or
    include)."""
    selected = False
    for key, line, column, value in _prisma_pairs(node, content, found):
        if key in _PRISMA_FILTERS:
            before = len(found.uses)
            _prisma_filter(value, content, model, models, found)
            found.filtering.update((u[3], u[4]) for u in found.uses[before:])
        elif key in _PRISMA_WRITES:
            for item in _prisma_items(value, found):
                _prisma_write(item, content, model, models, found)
        elif key == "select":
            selected = True
            _prisma_select(value, content, model, models, found, root)
        elif key == "include":
            if root:
                found.rows = True
            _prisma_select(value, content, model, models, found, root, True)
        elif key == "omit":
            pass
        elif key == "orderBy":
            for item in _prisma_items(value, found):
                _prisma_order(item, content, model, models, found)
        elif key in _PRISMA_FIELD_LISTS:
            for item in _prisma_items(value, found):
                name = _script_string(item, content) if item is not None else None
                if name is None or not _prisma_field(model, name, found):
                    found.complete = False
                    continue
                found.uses.append(
                    (
                        model.model,
                        name,
                        False,
                        item.start_point.row + 1,
                        item.start_point.column,
                    )
                )
        elif key in _PRISMA_AGGREGATES:
            value = _prisma_object(value)
            if value is not None and value.type == "true":
                continue
            for name, at_line, at_column, _ in _prisma_pairs(value, content, found):
                if name == "_all":
                    continue
                if not _prisma_field(model, name, found):
                    found.complete = False
                    continue
                found.uses.append((model.model, name, False, at_line, at_column))
        elif key not in _PRISMA_IGNORED:
            found.complete = False
    if root and not selected and method not in _PRISMA_NO_ROWS:
        found.rows = True


def _prisma_field(model, name, found):
    return any(field == name for field, _ in model.columns)


def _prisma_link(model, name):
    return next((link for link in model.links if link[0] == name), None)


def _prisma_filter(node, content, model, models, found, pairs=None):
    """A WhereInput: fields, compound keys, AND/OR/NOT and relation filters."""
    if pairs is None:
        pairs = _prisma_pairs(node, content, found)
    for key, line, column, value in pairs:
        if key in _PRISMA_LOGICAL:
            for item in _prisma_items(value, found):
                _prisma_filter(item, content, model, models, found)
        elif _prisma_field(model, key, found):
            found.uses.append((model.model, key, False, line, column))
        elif (compound := dict(model.compounds).get(key)) is not None:
            inner = {
                k: (at_line, at_column)
                for k, at_line, at_column, _ in (
                    _prisma_pairs(value, content, PrismaColumns())
                )
            }
            for name in compound:
                at_line, at_column = inner.get(name, (line, column))
                found.uses.append((model.model, name, False, at_line, at_column))
        elif (link := _prisma_link(model, key)) is not None:
            related = models(link[1])
            value = _prisma_object(value)
            if related is None:
                found.complete = False
            elif value is None or value.type == "null":
                # A to-one relation that is null: its foreign key is read.
                for name in link[2]:
                    found.uses.append((model.model, name, False, line, column))
            else:
                # Rows are picked through the relation by its foreign key
                # fields, where this model holds them.
                for name in link[2]:
                    found.uses.append((model.model, name, False, line, column))
                pairs = _prisma_pairs(value, content, PrismaColumns())
                if pairs and all(k in _PRISMA_RELATION_FILTERS for k, *_ in pairs):
                    for _, _, _, inner in pairs:
                        if _prisma_object(inner) is not None and (
                            _prisma_object(inner).type == "null"
                        ):
                            continue
                        _prisma_filter(inner, content, related, models, found)
                else:
                    _prisma_filter(value, content, related, models, found)
        else:
            found.complete = False


def _prisma_select(node, content, model, models, found, root, include=False):
    """A Select or Include: fields read, and relations with their own
    query arguments."""
    for key, line, column, value in _prisma_pairs(node, content, found):
        value_node = _prisma_object(value)
        if _prisma_field(model, key, found) and not include:
            if value_node is not None and value_node.type == "false":
                continue
            found.uses.append((model.model, key, False, line, column))
        elif (link := _prisma_link(model, key)) is not None:
            related = models(link[1])
            if related is None:
                found.complete = False
                continue
            # The relation's own foreign key fields are read to join it.
            for name in link[2]:
                found.uses.append((model.model, name, False, line, column))
            if value_node is None or value_node.type != "false":
                found.loads.append(((key,), link[1], line, column))
            if value_node is not None and value_node.type == "true":
                # Every field of the related rows comes back.
                found.rows = True
            elif value_node is not None and value_node.type != "false":
                inner = PrismaColumns()
                _prisma_arguments(value_node, content, related, models, inner, False)
                found.uses.extend(inner.uses)
                found.loads.extend(
                    ((key, *path), related_model, *at)
                    for path, related_model, *at in inner.loads
                )
                found.filtering |= inner.filtering
                found.complete = found.complete and inner.complete
                selects = {k for k, *_ in _prisma_pairs(value_node, content, inner)}
                if "select" not in selects:
                    found.rows = True
        elif key == "_count":
            continue
        else:
            found.complete = False


def _prisma_order(node, content, model, models, found):
    """An OrderByInput: a field, or a relation's own order."""
    for key, line, column, value in _prisma_pairs(node, content, found):
        if _prisma_field(model, key, found):
            found.uses.append((model.model, key, False, line, column))
        elif (link := _prisma_link(model, key)) is not None:
            related = models(link[1])
            if related is None:
                found.complete = False
                continue
            _prisma_order(value, content, related, models, found)
        elif key not in ("_count", "_relevance"):
            found.complete = False


def _prisma_write(node, content, model, models, found, pairs=None):
    """A CreateInput or UpdateInput: fields written. A relation key writes
    the foreign key fields this model holds, and its nested writes
    (create, connect, update, ...) name the related model's fields."""
    if pairs is None:
        pairs = _prisma_pairs(node, content, found)
    for key, line, column, value in pairs:
        if _prisma_field(model, key, found):
            found.uses.append((model.model, key, True, line, column))
        elif (link := _prisma_link(model, key)) is not None:
            for name in link[2]:
                found.uses.append((model.model, name, True, line, column))
            related = models(link[1])
            if related is None:
                found.complete = False
                continue
            _prisma_nested(value, content, related, models, found)
        else:
            found.complete = False


def _prisma_nested(node, content, model, models, found):
    """A relation's nested writes in a data object, on its related model."""

    def write(value):
        for item in _prisma_items(value, found):
            _prisma_write(item, content, model, models, found)

    def where(value):
        for item in _prisma_items(value, found):
            _prisma_filter(item, content, model, models, found)

    def parts(value, *names):
        """Each element's values of ``names``, as a dict of lists."""
        for item in _prisma_items(value, found):
            pairs = _prisma_pairs(item, content, found)
            if any(k not in names for k, *_ in pairs):
                found.complete = False
            yield {k: v for k, _, _, v in pairs}

    for key, _, _, value in _prisma_pairs(node, content, found):
        flag = _prisma_object(value)
        if flag is not None and flag.type in ("true", "false"):
            continue
        if key == "create":
            write(value)
        elif key == "createMany":
            for item in parts(value, "data", "skipDuplicates"):
                write(item.get("data"))
        elif key == "connectOrCreate":
            for item in parts(value, "where", "create"):
                where(item.get("where"))
                write(item.get("create"))
        elif key in ("connect", "delete", "deleteMany", "disconnect", "set"):
            where(value)
        elif key == "upsert":
            for item in parts(value, "where", "create", "update"):
                if "where" in item:
                    where(item["where"])
                write(item.get("create"))
                write(item.get("update"))
        elif key in ("update", "updateMany"):
            for item in _prisma_items(value, found):
                keys = {k for k, *_ in _prisma_pairs(item, content, PrismaColumns())}
                if "data" in keys and keys <= {"where", "data"}:
                    for k, _, _, v in _prisma_pairs(item, content, found):
                        if k == "where":
                            where(v)
                        else:
                            write(v)
                else:
                    _prisma_write(item, content, model, models, found)
        else:
            found.complete = False


# Go: database/sql, sqlx, pgx and GORM ---------------------------------------

GO_SQL_PACKAGES = (
    "database/sql",
    "github.com/jmoiron/sqlx",
    "github.com/jackc/pgx",
    "github.com/lib/pq",
    "github.com/go-sql-driver/mysql",
    "github.com/mattn/go-sqlite3",
    "modernc.org/sqlite",
    "gorm.io/gorm",
    "github.com/jinzhu/gorm",
    "github.com/uptrace/bun",
)
# Methods whose arguments hold SQL text (database/sql, sqlx, pgx, GORM Raw
# and Exec, bun's NewRaw).
GO_SQL_METHODS = {
    "Query",
    "QueryRow",
    "QueryContext",
    "QueryRowContext",
    "Exec",
    "ExecContext",
    "Prepare",
    "PrepareContext",
    "Queryx",
    "QueryRowx",
    "QueryxContext",
    "QueryRowxContext",
    "Select",
    "SelectContext",
    "Get",
    "GetContext",
    "MustExec",
    "MustExecContext",
    "NamedExec",
    "NamedExecContext",
    "NamedQuery",
    "NamedQueryContext",
    "Preparex",
    "PreparexContext",
    "Raw",
    "NewRaw",
}


def _go_string(node, content):
    """The text of Go string literals joined with ``+`` (other operands are
    PLACEHOLDER), or None when the expression holds no literal."""
    if node is None:
        return None
    if node.type == "raw_string_literal":
        return "".join(
            _text(c, content)
            for c in node.named_children
            if c.type == "raw_string_literal_content"
        )
    if node.type == "interpreted_string_literal":
        return "".join(
            _text(c, content)
            for c in node.named_children
            if c.type in ("interpreted_string_literal_content", "escape_sequence")
        )
    if node.type == "parenthesized_expression" and node.named_children:
        return _go_string(node.named_children[0], content)
    if node.type == "call_expression":
        # sqlx's Rebind(query) only rewrites bind markers.
        function = node.child_by_field_name("function")
        arguments = node.child_by_field_name("arguments")
        if (
            function is not None
            and function.type == "selector_expression"
            and _text(function.child_by_field_name("field"), content) == "Rebind"
            and arguments is not None
            and len(arguments.named_children) == 1
        ):
            return _go_string(arguments.named_children[0], content)
        return None
    if (
        node.type == "binary_expression"
        and _text(node.child_by_field_name("operator"), content) == "+"
    ):
        left = _go_string(node.child_by_field_name("left"), content)
        right = _go_string(node.child_by_field_name("right"), content)
        if left is None and right is None:
            return None
        return (PLACEHOLDER if left is None else left) + (
            PLACEHOLDER if right is None else right
        )
    return None


def _go_imports(root, content):
    paths = []
    for node in root.named_children:
        if node.type != "import_declaration":
            continue
        stack = [node]
        while stack:
            current = stack.pop()
            if current.type == "import_spec":
                path = _go_string(current.child_by_field_name("path"), content)
                if path:
                    paths.append(path)
            stack.extend(current.named_children)
    return paths


@dataclass(frozen=True)
class GoTableName:
    """A ``TableName() string`` method returning a literal (GORM)."""

    file: str
    type_name: str
    table: str
    line: int
    column: int


def extract_go_sql(tree, content, file, definitions):
    """(table names, SQL uses) of one Go file importing a SQL package:
    GORM ``TableName`` methods returning a literal, and SQL text passed to
    database/sql, sqlx, pgx, GORM or bun query methods."""
    root = tree.root_node
    if not any(
        p == g or p.startswith(g + "/")
        for p in _go_imports(root, content)
        for g in GO_SQL_PACKAGES
    ):
        return [], []
    names, uses = [], []
    stack = [root]
    while stack:
        node = stack.pop()
        stack.extend(reversed(node.named_children))
        if node.type == "method_declaration":
            if _text(node.child_by_field_name("name"), content) != "TableName":
                continue
            receiver = node.child_by_field_name("receiver")
            types = [
                c
                for c in (receiver.named_children if receiver else ())
                if c.type == "parameter_declaration"
            ]
            written = types[0].child_by_field_name("type") if types else None
            if written is not None and written.type == "pointer_type":
                written = written.named_children[0] if written.named_children else None
            body = node.child_by_field_name("body")
            statements = [
                s
                for s in (body.named_children if body is not None else ())
                for s in (s.named_children if s.type == "statement_list" else [s])
                if s.type != "comment"
            ]
            if (
                written is None
                or written.type != "type_identifier"
                or len(statements) != 1
                or statements[0].type != "return_statement"
            ):
                continue
            values = [
                v
                for e in statements[0].named_children
                for v in (e.named_children if e.type == "expression_list" else [e])
            ]
            table = _go_string(values[0], content) if len(values) == 1 else None
            if not table or PLACEHOLDER in table:
                continue
            names.append(
                GoTableName(
                    file,
                    _text(written, content),
                    table_key(table.rpartition(".")[2]),
                    node.start_point.row + 1,
                    node.start_point.column,
                )
            )
        elif node.type == "call_expression":
            function = node.child_by_field_name("function")
            if function is None or function.type != "selector_expression":
                continue
            if _text(function.child_by_field_name("field"), content) not in (
                GO_SQL_METHODS
            ):
                continue
            arguments = node.child_by_field_name("arguments")
            text = next(
                (
                    t
                    for a in (arguments.named_children if arguments else ())[:3]
                    for t in [_go_string(a, content)]
                    if t is not None
                ),
                None,
            )
            if text is None:
                continue
            words = re.findall(r"[A-Za-z_]+", _COMMENT_OR_STRING.sub(_blank, text))
            if not words or words[0].lower() not in SQL_VERBS:
                continue
            statement = statement_tables(text)
            if not statement.names_tables() and PLACEHOLDER in text:
                statement = None
            uses.append(
                SqlUse(
                    file,
                    _innermost(definitions, file, node),
                    "go-sql",
                    False,
                    statement,
                    node.start_point.row + 1,
                    node.start_point.column,
                )
            )
    return names, uses


GORM_MODULES = ("gorm.io/gorm", "github.com/jinzhu/gorm")
# xorm: the modules, and its Session and Engine methods (declared in
# xorm.io/xorm, or on its Interface) that read or write the table of the
# model (bean) passed to them.
XORM_MODULES = ("xorm.io/xorm", "github.com/go-xorm/xorm")
XORM_READS = {
    "Get",
    "Find",
    "FindAndCount",
    "Count",
    "Exist",
    "Iterate",
    "Rows",
    "Sum",
    "Sums",
    "SumInt",
    "SumsInt",
}
XORM_WRITES = {"Insert", "InsertOne", "InsertMulti", "Update", "Delete"}


def _sql_package(path):
    return any(path == g or path.startswith(g + "/") for g in GO_SQL_PACKAGES)


def _owner_at(definitions, file, line, column):
    """The innermost declaration of ``file`` holding (line, column)."""
    best = None
    for d in _of_file(definitions, file):
        if (
            (d.line, d.column)
            <= (line, column)
            <= (
                d.end_line,
                d.end_column,
            )
        ):
            size = (d.end_line - d.line, d.end_column - d.column)
            if best is None or size < best[0]:
                best = (size, d.id)
    return best[1] if best else None


def go_sql_from_facts(calls, definitions, text_params=None, built=()):
    """SQL uses of Go calls the type checker resolved (``go_facts``): a
    method of GO_SQL_METHODS declared in a Go SQL package, or returning one
    of its types (an interface such as sqlc's DBTX), passed SQL text that
    gofacts computes: constants, ``+`` joins and the texts a local variable
    may hold there, one per path; the call may run any of them. SQL passed
    as a parameter of the module's function or method holding the call
    (a helper such as ``fetch(ctx, query)``) is the text each of its calls
    passes there, where gofacts knows it (``text_params``). SQL a query
    builder built (``built``, go_builder_statements) is the text of the
    last statement assigned to the variable above the call."""
    held = defaultdict(list)
    for statement in built:
        for ref, line in statement.texts:
            held[(statement.file, ref)].append((line, statement.statement.text))
    uses = []
    for call in calls:
        if call.method not in GO_SQL_METHODS or not (
            _sql_package(call.declared)
            or any(map(_sql_package, call.results))
            or any(map(_sql_package, call.implementers))
        ):
            continue
        # A package function takes the database first (sqlx's
        # GetContext(ctx, db, &dest, query)): one argument further.
        first = 3 if call.receiver else 4
        texts = next((t for t in call.texts[:first] if t is not None), None)
        if texts is None and held:
            assigned = next(
                (
                    held[(call.file, r)]
                    for r in call.refs[:first]
                    if r is not None and (call.file, r) in held
                ),
                (),
            )
            above = [(line, text) for line, text in assigned if line <= call.line]
            if above:
                texts = (max(above)[1],)
        if texts is None and text_params:
            passed = next(
                (text_params[r] for r in call.refs[:first] if r in text_params),
                None,
            )
            if passed:
                texts = tuple(
                    dict.fromkeys(t for _, ts in sorted(passed.items()) for t in ts)
                )
        if texts is None:
            continue
        statements = []
        for text in texts:
            words = re.findall(r"[A-Za-z_]+", _COMMENT_OR_STRING.sub(_blank, text))
            if words and words[0].lower() in SQL_VERBS:
                statements.append((text, statement_tables(text)))
        if not statements:
            continue
        # The tables of every path that reaches the call: it may run any.
        statement = (
            statements[0][1]
            if len(statements) == 1
            else Statement(
                tuple(dict.fromkeys(t for _, s in statements for t in s.reads)),
                tuple(dict.fromkeys(t for _, s in statements for t in s.writes)),
                # The weakest reader of any path.
                next(
                    (s.reader for _, s in statements if s.reader != "sqlglot"),
                    "sqlglot",
                ),
                alternatives=tuple(s for _, s in statements),
                catalogs=tuple(
                    dict.fromkeys(t for _, s in statements for t in s.catalogs)
                ),
            )
        )
        if not statement.names_tables() and any(
            PLACEHOLDER in text for text, _ in statements
        ):
            statement = None
        uses.append(
            SqlUse(
                call.file,
                _owner_at(definitions, call.file, call.line, call.column),
                "go-sql-types",
                False,
                statement,
                call.line,
                call.column,
            )
        )
    return uses


# sqlx's methods that fill a destination struct (or slice of structs) from a
# query's rows by output name: Get, Select and their Context forms.
GO_NAMED_ROW_METHODS = {"Get", "GetContext", "Select", "SelectContext"}
_GO_DB_TAG = re.compile(r'(?:^|\s)db:"([^"]*)"')


def go_named_fields(models, kind, seen=()):
    """{output name: (model, field)} of the struct ``kind`` (import path,
    name) as sqlx's mapper reads it: each exported field under the name
    its db tag gives, else its name in lower case; a field tagged ``-``
    is skipped, and an embedded struct with no tag name holds its fields at
    the same level (the outer struct's own fields first)."""
    model = models.get(kind)
    if model is None or kind in seen:
        return {}
    own, inner = {}, {}
    for field in model.fields:
        tag = _GO_DB_TAG.search(field.tag or "")
        name = tag.group(1).split(",")[0] if tag else ""
        if name == "-":
            continue
        if field.embedded and not name:
            for key, value in go_named_fields(
                models, field.type, (*seen, kind)
            ).items():
                inner.setdefault(key, value)
        elif field.name[:1].isupper():
            own.setdefault(name or field.name.lower(), (model, field))
    return {**inner, **own}


_DDL_WORD = re.compile(r"\b(?:CREATE|ALTER|DROP)\b", re.IGNORECASE)


def go_code_migrations(calls):
    """{directory: [(file, tables, changes, keys, key changes)]} of the
    schema statements Go
    code runs: SQL text gofacts computes for a call of GO_SQL_METHODS (as
    go_sql_from_facts reads it) holding CREATE TABLE, ALTER TABLE or DROP,
    read as a SQL file's (extract_ddl, extract_schema_changes,
    extract_column_changes) and placed at the call (a line of the text
    counted from the call's). A directory's files are one migration set,
    replayed in file order and, in a file, in the order the calls are
    written: a migration list written in code. Text the code does not fix,
    and a call that may run several texts, are left out."""
    found = defaultdict(lambda: defaultdict(lambda: ([], [], [], [])))
    for call in calls:
        if call.method not in GO_SQL_METHODS or not (
            _sql_package(call.declared)
            or any(map(_sql_package, call.results))
            or any(map(_sql_package, call.implementers))
        ):
            continue
        first = 3 if call.receiver else 4
        texts = next((t for t in call.texts[:first] if t is not None), None)
        if not texts or len(texts) != 1:
            continue
        # A name after a prefix the code does not fix declares the table
        # by the name written.
        text = unprefixed(texts[0])
        if PLACEHOLDER in text or not _DDL_WORD.search(text):
            continue
        content = text.encode()

        def placed(item):
            return replace(item, file=call.file, line=call.line + item.line - 1)

        tables = [
            replace(
                placed(t),
                reader="go-code",
                columns=tuple(
                    (name, call.file, call.line + line - 1)
                    for name, _, line in t.columns
                ),
            )
            for t in extract_ddl(call.file, content) or ()
        ]
        dropped = extract_schema_changes(call.file, content) or ((), ())
        drops = [placed(c) for c in dropped[0]]
        changes = drops + [
            placed(c) for c in extract_column_changes(call.file, content)[0]
        ]
        keys = [
            placed(k) for k in (extract_foreign_keys(call.file, content) or ((),))[0]
        ]
        if not tables and not changes and not keys:
            continue
        held = found[posixpath.dirname(call.file)][call.file]
        held[0].extend(tables)
        held[1].extend(changes)
        held[2].extend(keys)
        held[3].extend(drops)
    return {
        directory: [(file, *held) for file, held in files.items()]
        for directory, files in found.items()
    }


def go_row_scans(calls):
    """{(file, line, column) of a Go SQL call (as go_sql_from_facts places
    it): (line, destinations) of each Scan of the row or rows it returns},
    the destinations being the references (GoRef) of the arguments in
    order, None where an argument is not a variable or field. Scan is the
    method database/sql's Row and Rows, pgx's Row and Rows and sqlx's Row
    and Rows document for copying a row's columns, in the order the query
    returns them, into the values its arguments point to. A Scan is tied
    to its query by the type checker's references: called on the query
    call itself, or on a variable a SQL call of GO_SQL_METHODS is assigned
    to, the last such assignment written above it in the same file. A
    query run on a prepared statement stands for the Prepare call."""
    sql = [
        call
        for call in calls
        if call.method in GO_SQL_METHODS
        and (
            _sql_package(call.declared)
            or any(map(_sql_package, call.results))
            or any(map(_sql_package, call.implementers))
        )
    ]
    by_call, assigned = {}, defaultdict(list)
    for call in sql:
        place = (call.file, call.line, call.column)
        if call.reference is not None:
            by_call[call.reference] = place
        if call.assigned is not None and call.assigned[0] == "o":
            assigned[call.assigned].append(place)

    def query(ref, file, line):
        """The SQL call whose result ``ref`` is at ``line`` of ``file``."""
        if ref in by_call:
            return by_call[ref]
        above = [p for p in assigned.get(ref, ()) if p[0] == file and p[1] <= line]
        return max(above, default=None)

    # A query run on a prepared statement (Prepare's result) runs the SQL
    # Prepare was given: its rows are that statement's.
    prepared = {}
    for call in sql:
        source = query(call.operand, call.file, call.line)
        if source is not None:
            prepared[(call.file, call.line, call.column)] = source

    def statement(place):
        seen = {place}
        while place in prepared and prepared[place] not in seen:
            place = prepared[place]
            seen.add(place)
        return place

    scans = defaultdict(list)
    for call in calls:
        if call.method != "Scan" or not _sql_package(call.declared) or not call.refs:
            continue
        place = query(call.operand, call.file, call.line)
        if place is not None:
            scans[statement(place)].append(
                (
                    call.name_line or call.line,
                    tuple(r if r and r[0] == "o" else None for r in call.refs),
                )
            )
    return dict(scans)


# SQL query builders whose methods name the table a statement reads or
# writes, by the import path they are declared in: squirrel and goqu.
GO_QUERY_BUILDERS = ("github.com/Masterminds/squirrel", "github.com/doug-martin/goqu")


def _query_builder_package(path, shaped=()):
    """The GO_QUERY_BUILDERS entry an import path is (a major version
    suffix aside), or the path itself when gofacts found the package has a
    query builder's API (``shaped``: a fork, a copy); else None."""
    path = path or ""
    if path in shaped:
        return path
    base = re.sub(r"/v\d+$", "", path)
    return base if base in GO_QUERY_BUILDERS else None


# Methods (or package functions) whose first argument names a table, with
# whether the statement writes it. A From on a delete builder names the
# table deleted from; on an update builder (UPDATE ... FROM), a table read.
# A method named for a join clause with its options after it (Join...:
# JoinWithOption) reads its table too.
_BUILDER_READS = {
    "From",
    "Join",
    "LeftJoin",
    "RightJoin",
    "InnerJoin",
    "CrossJoin",
    "FullJoin",
    "FullOuterJoin",
    "LeftOuterJoin",
    "RightOuterJoin",
}
_BUILDER_WRITES = {
    "Insert",
    "Replace",
    "Into",
    "Update",
    "Table",
    "Delete",
    "InsertInto",
    "ReplaceInto",
    "DeleteFrom",
}
# The statements that write, as a builder type's name spells them.
_WRITING_STATEMENTS = ("Insert", "Replace", "Update", "Delete")


def _builder_writes(method, receiver):
    """Whether a query builder's ``method`` on a ``receiver`` type (its name)
    writes the table it names, False when it reads it, None when it names
    none."""
    if method in _BUILDER_READS or method.startswith("Join"):
        return method == "From" and "Delete" in receiver
    if method == "Table":
        # A writing statement's table (squirrel's UpdateBuilder.Table);
        # elsewhere the table a query selects from (ent's
        # DialectBuilder.Table, its package function).
        return any(k in receiver for k in _WRITING_STATEMENTS)
    if method in _BUILDER_WRITES:
        return True
    return None


def _builder_table(text):
    """The table a query builder's table argument names: its first word,
    with quotes, a schema and an alias or join condition after it dropped;
    a literal name after an unknown prefix marked (``\x00name``); None for
    a subquery or a name the code does not fix."""
    prefixed = re.match(r"\s*\x00([A-Za-z_]\w*)\s*$", text)
    if prefixed:
        # A literal name after a prefix the code does not fix
        # (tablePrefix + "blocks"): marked, for a declared table to resolve
        # (data-contracts' ``prefixed_links``).
        return "\x00" + prefixed.group(1)
    match = re.match(r"\s*([\w.`\"\[\]]+)", text)
    # A name the code completes at run time ("t_" + suffix) is not fixed.
    if not match or text[match.end() : match.end() + 1] == PLACEHOLDER:
        return None
    name = re.sub(r"[`\"\[\]]", "", match.group(1)).rsplit(".", 1)[-1]
    return name or None


def go_query_builder_from_facts(calls, definitions, shaped=(), wrapped=()):
    """Tables of Go SQL query builder calls the type checker resolved
    (``go_facts``) to a method or package function of GO_QUERY_BUILDERS
    or of a package gofacts found has a builder's API (``shaped``),
    whose first argument names a table (``_BUILDER_READS`` and
    ``_BUILDER_WRITES``), with that argument's text computed by gofacts
    (constants, locals and ``+`` joins; every path's text)."""
    uses = []
    for call in calls:
        # The builder's own package (a major version suffix aside), not one
        # of its expression packages (goqu/exp's IdentifierExpression.Table
        # names a column's qualifier).
        if _query_builder_package(call.declared, shaped) is None:
            continue
        writes = _builder_writes(call.method, call.receiver[1] if call.receiver else "")
        if writes is None:
            continue

        def builders_own(kind):
            return kind and (
                _query_builder_package(kind[0], shaped) is not None
                or (kind[0] + "/").startswith(tuple(p + "/" for p in GO_QUERY_BUILDERS))
            )

        # The table is the first argument; one of the builder's own types
        # before it is an option (a join's kind: JoinWithOption(InnerJoin,
        # "t", ...)). Text gofacts gives for an expression of the builder's
        # own types (goqu.T("t").As("x")) is not a table name.
        at = 0
        while at < len(call.types) - 1 and builders_own(call.types[at]):
            at += 1
        texts = call.texts[at] if at < len(call.texts) else None
        kind = call.types[at] if at < len(call.types) else None
        if not texts or builders_own(kind):
            continue
        tables = tuple(dict.fromkeys(t for t in map(_builder_table, texts) if t))
        if not tables:
            continue
        uses.append(
            SqlUse(
                call.file,
                _owner_at(definitions, call.file, call.line, call.column),
                "go-query-builder",
                False,
                Statement(
                    () if writes else tables, tables if writes else (), "builder"
                ),
                call.line,
                call.column,
            )
        )
    # Calls of the module's own wrappers of a builder method that pass the
    # table on, and builder calls whose table or builder is held elsewhere
    # (gofacts builder_table): the call names the table.
    named = {
        (use.file, use.line, use.column, table)
        for use in uses
        for table in use.statement.reads + use.statement.writes
    }
    for use in wrapped:
        if _query_builder_package(use.declared, shaped) is None:
            continue
        writes = _builder_writes(use.method, use.receiver or "")
        if writes is None:
            continue
        table = _builder_table(use.text)
        if not table or (use.file, use.line, use.column, table) in named:
            continue
        named.add((use.file, use.line, use.column, table))
        uses.append(
            SqlUse(
                use.file,
                _owner_at(definitions, use.file, use.line, use.column),
                "go-query-builder",
                False,
                Statement(
                    () if writes else (table,), (table,) if writes else (), "builder"
                ),
                use.line,
                use.column,
            )
        )
    return uses


# Clauses of a query builder that name the statement's columns: the select
# list (or, on a writing statement, the inserted columns), assignments (a
# column and its value, a raw ``col = expr`` or a map of columns) and
# conditions (raw SQL, or a map of columns compared with values). They are
# named for the SQL clause they write, as the builders name them.
_BUILDER_COLUMNS = {"Select", "SelectMore", "Columns", "Column", "Cols"}
_BUILDER_ASSIGNMENTS = {"Set", "SetMore", "SetMap", "Assign"}
_BUILDER_CONDITIONS = {"Where", "Having"}


@dataclass(frozen=True)
class BuilderStatement:
    """The SQL a Go query builder's calls build together, written out for
    its columns, and the variables the built text is assigned to."""

    file: str
    owner_id: str | None
    line: int
    column: int
    statement: Statement
    texts: tuple  # ((variable reference, line), ...)


def go_builder_statements(calls, definitions, shaped=()):
    """The statements Go query builder calls build (see
    go_query_builder_from_facts for the calls), written out as SQL so its
    columns are read like any statement's. The calls of one statement are
    tied by the type checker's references: a call on the builder another
    call returned or a variable holds (``sb.Select(...)``, ``sb.From(...)``,
    ``sq.Select(...).From(...)``). Its tables are the table clauses'; its
    columns the arguments of the clauses that name them
    (``_BUILDER_COLUMNS``, ``_BUILDER_ASSIGNMENTS``,
    ``_BUILDER_CONDITIONS``) whose text gofacts computes, or the constant
    keys of a map literal; anything the code does not fix is left out. A
    statement with no column, mixed kinds of statement or a table the code
    does not fix is not written."""
    builder = [c for c in calls if _query_builder_package(c.declared, shaped)]
    parent = {}

    def find(x):
        while parent.setdefault(x, x) != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def own(kind):
        return kind is not None and _query_builder_package(kind[0], shaped)

    def holds_builder(call):
        # A package function starts a statement; a method returning one of
        # the builder's types goes on with it (Where returns the builder,
        # Build returns the text).
        return not call.result_types or own(call.result_types[0])

    for call in builder:
        refs = [call.reference, call.operand]
        if holds_builder(call):
            refs.append(call.assigned)
        refs = [r for r in refs if r is not None]
        for r in refs[1:]:
            parent[find(r)] = find(refs[0])
    groups = defaultdict(list)
    for call in builder:
        key = call.reference or call.operand
        if key is not None:
            groups[(call.file, find(key))].append(call)

    def strings(call, index):
        """The texts an argument may be: each path's text, a string
        slice's elements, else a map literal's constant keys."""
        if index < len(call.texts) and call.texts[index]:
            return list(call.texts[index]), False
        value = call.values[index] if index < len(call.values) else None
        if value is not None and value.strings:
            return [s for s in value.strings if s], False
        entries = call.entries[index] if index < len(call.entries) else None
        return [e[0] for e in entries or () if e[0]], True

    statements = []
    for (file, _), members in groups.items():
        members.sort(key=lambda c: (c.line, c.column))
        kinds, tables, joins = set(), [], []
        columns, assignments, conditions = [], [], []
        fixed = True
        for call in members:
            receiver = call.receiver[1] if call.receiver else ""
            writes = _builder_writes(call.method, receiver)
            texts = [
                (i, t)
                for i, kind in enumerate(call.types or (None,) * len(call.texts))
                if not own(kind)
                for t in [strings(call, i)]
                if t[0] and not t[1]
            ]
            if writes is not None:
                if not texts or len(texts[0][1][0]) != 1:
                    fixed = False
                    continue
                table = texts[0][1][0][0]
                marked = _builder_table(table)
                if marked and marked.startswith("\x00"):
                    # A literal name after a configured prefix: kept marked,
                    # for the declared table's columns.
                    table = marked
                if writes:
                    named = call.method + receiver
                    kinds.add(
                        next(
                            (k for k in _WRITING_STATEMENTS if k in named),
                            "Insert" if call.method == "Into" else None,
                        )
                    )
                    tables.append(table)
                elif call.method == "From" and not joins:
                    tables.append(table)
                else:
                    on = [t for _, (ts, _) in texts[1:] for t in ts]
                    joins.append(
                        table
                        + (" ON " + " AND ".join(f"({t})" for t in on) if on else "")
                    )
                continue
            for index in range(len(call.texts)):
                values, keys = strings(call, index)
                if call.method in _BUILDER_COLUMNS and not keys:
                    columns.extend(values)
                elif call.method in _BUILDER_ASSIGNMENTS:
                    if keys:
                        assignments.extend(f"{k} = ?" for k in values)
                    elif index == 0:
                        assignments.extend(
                            v if "=" in v else f"{v} = ?" for v in values
                        )
                elif call.method in _BUILDER_CONDITIONS:
                    conditions.extend(f"{v} = ?" if keys else v for v in values)
        kinds.discard(None)
        if not fixed or len(kinds) > 1 or not tables:
            continue
        kind = next(iter(kinds), "Select")
        where = (
            " WHERE " + " AND ".join(f"({c})" for c in dict.fromkeys(conditions))
            if conditions
            else ""
        )
        columns = list(dict.fromkeys(columns))
        if kind == "Select" and columns:
            text = (
                f"SELECT {', '.join(columns)} FROM {', '.join(tables)}"
                + "".join(f" JOIN {j}" for j in joins)
                + where
            )
        elif kind == "Update" and assignments and len(tables) == 1:
            text = f"UPDATE {tables[0]} SET {', '.join(assignments)}{where}"
        elif kind in ("Insert", "Replace") and columns and len(tables) == 1:
            text = (
                f"INSERT INTO {tables[0]} ({', '.join(columns)}) "
                f"VALUES ({', '.join('?' * len(columns))})"
            )
        elif kind == "Delete" and conditions and len(tables) == 1:
            text = f"DELETE FROM {tables[0]}{where}"
        else:
            continue
        if PLACEHOLDER in unprefixed(text):
            continue
        if PLACEHOLDER in text:
            # Read with the prefixes dropped once the tables are known
            # (``Statement.prefixed_text``); the marked names until then.
            if statement_tables(unprefixed(text)).reader != "sqlglot":
                continue
            statement = replace(statement_tables(text), text=text)
        else:
            statement = statement_tables(text)
            if statement.reader != "sqlglot":
                continue
        first = members[0]
        statements.append(
            BuilderStatement(
                file,
                _owner_at(definitions, file, first.line, first.column),
                first.line,
                first.column,
                statement,
                tuple(
                    (c.assigned, c.line)
                    for c in members
                    if c.assigned is not None and not holds_builder(c)
                ),
            )
        )
    return statements


# Ruby on Rails: ActiveRecord models and db/schema.rb -------------------------


class RailsInflections:
    """ActiveSupport::Inflector::Inflections (activesupport 8.0): rules
    defined later are tried first, the first that matches replaces once, and
    uncountable words stay as they are. Acronyms change ``underscore``."""

    def __init__(self):
        self.plurals, self.singulars, self.uncountables = [], [], []
        self.acronyms = {}

    def copy(self):
        other = RailsInflections()
        other.plurals = list(self.plurals)
        other.singulars = list(self.singulars)
        other.uncountables = list(self.uncountables)
        other.acronyms = dict(self.acronyms)
        return other

    def plural(self, pattern, replacement, flags=re.IGNORECASE):
        self.plurals.insert(0, (re.compile(pattern, flags), replacement))

    def singular(self, pattern, replacement, flags=re.IGNORECASE):
        self.singulars.insert(0, (re.compile(pattern, flags), replacement))

    def rule(self, kind, string, replacement):
        """``inflect.plural "string", "replacement"`` (or singular): a
        literal rule, which also makes both words countable."""
        self.uncountables = [
            w for w in self.uncountables if w not in (string, replacement)
        ]
        rules = self.plurals if kind == "plural" else self.singulars
        rules.insert(
            0, (re.compile(re.escape(string)), replacement.replace("\\", "\\\\"))
        )

    def uncountable(self, *words):
        self.uncountables.extend(w.lower() for w in words)

    def acronym(self, word):
        self.acronyms[word.lower()] = word

    def irregular(self, singular, plural):
        self.uncountables = [
            w for w in self.uncountables if w not in (singular, plural)
        ]
        s0, srest, p0, prest = singular[0], singular[1:], plural[0], plural[1:]
        e = re.escape
        if s0.upper() == p0.upper():
            self.plural(f"({e(s0)}){e(srest)}$", "\\1" + prest)
            self.plural(f"({e(p0)}){e(prest)}$", "\\1" + prest)
            self.singular(f"({e(s0)}){e(srest)}$", "\\1" + srest)
            self.singular(f"({e(p0)}){e(prest)}$", "\\1" + srest)
        else:
            su, sl, pu, pl = (
                e(s0.upper()),
                e(s0.lower()),
                e(p0.upper()),
                e(p0.lower()),
            )
            self.plural(f"{su}(?i:{e(srest)})$", p0.upper() + prest, 0)
            self.plural(f"{sl}(?i:{e(srest)})$", p0.lower() + prest, 0)
            self.plural(f"{pu}(?i:{e(prest)})$", p0.upper() + prest, 0)
            self.plural(f"{pl}(?i:{e(prest)})$", p0.lower() + prest, 0)
            self.singular(f"{su}(?i:{e(srest)})$", s0.upper() + srest, 0)
            self.singular(f"{sl}(?i:{e(srest)})$", s0.lower() + srest, 0)
            self.singular(f"{pu}(?i:{e(prest)})$", s0.upper() + srest, 0)
            self.singular(f"{pl}(?i:{e(prest)})$", s0.lower() + srest, 0)

    def _apply(self, word, rules):
        if not word or any(
            re.search(rf"\b{re.escape(u)}\Z", word, re.IGNORECASE)
            for u in self.uncountables
        ):
            return word
        for rule, replacement in rules:
            result, count = rule.subn(replacement, word, count=1)
            if count:
                return result
        return word

    def pluralize(self, word):
        return self._apply(word, self.plurals)

    def singularize(self, word):
        return self._apply(word, self.singulars)

    def underscore(self, name):
        """``AdminUser`` is ``admin_user``, ``HTTPLog`` is ``http_log``,
        ``A::B`` is ``a/b``; with the acronym GitHub, ``GitHubUser`` is
        ``github_user``."""
        if not re.search(r"[A-Z-]|::", name):
            return name
        word = name.replace("::", "/")
        if self.acronyms:
            acronym = "|".join(self.acronyms.values())
            word = re.sub(
                rf"(?:(?<=([A-Za-z\d]))|\b)({acronym})(?=\b|[^a-z])",
                lambda m: ("_" if m.group(1) is not None else "") + m.group(2).lower(),
                word,
            )
        word = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])|(?<=[a-z\d])(?=[A-Z])", "_", word)
        return word.replace("-", "_").lower()

    def table_name(self, class_name):
        """ActiveRecord's default table name of a base class: the
        demodulized class name, underscored and pluralized
        (``Admin::LineItem`` is ``line_items``), without prefixes."""
        return self.pluralize(self.underscore(class_name.rpartition("::")[2]))


def _english():
    english = RailsInflections()
    english.plural(r"$", "s", 0)
    english.plural(r"s$", "s")
    english.plural(r"^(ax|test)is$", r"\1es")
    english.plural(r"(octop|vir)us$", r"\1i")
    english.plural(r"(octop|vir)i$", r"\1i")
    english.plural(r"(alias|status)$", r"\1es")
    english.plural(r"(bu)s$", r"\1ses")
    english.plural(r"(buffal|tomat)o$", r"\1oes")
    english.plural(r"([ti])um$", r"\1a")
    english.plural(r"([ti])a$", r"\1a")
    english.plural(r"sis$", "ses")
    english.plural(r"(?:([^f])fe|([lr])f)$", r"\1\2ves")
    english.plural(r"(hive)$", r"\1s")
    english.plural(r"([^aeiouy]|qu)y$", r"\1ies")
    english.plural(r"(x|ch|ss|sh)$", r"\1es")
    english.plural(r"(matr|vert|ind)(?:ix|ex)$", r"\1ices")
    english.plural(r"^(m|l)ouse$", r"\1ice")
    english.plural(r"^(m|l)ice$", r"\1ice")
    english.plural(r"^(ox)$", r"\1en")
    english.plural(r"^(oxen)$", r"\1")
    english.plural(r"(quiz)$", r"\1zes")
    english.singular(r"s$", "")
    english.singular(r"(ss)$", r"\1")
    english.singular(r"(n)ews$", r"\1ews")
    english.singular(r"([ti])a$", r"\1um")
    english.singular(
        r"((a)naly|(b)a|(d)iagno|(p)arenthe|(p)rogno|(s)ynop|(t)he)(sis|ses)$",
        r"\1sis",
    )
    english.singular(r"(^analy)(sis|ses)$", r"\1sis")
    english.singular(r"([^f])ves$", r"\1fe")
    english.singular(r"(hive)s$", r"\1")
    english.singular(r"(tive)s$", r"\1")
    english.singular(r"([lr])ves$", r"\1f")
    english.singular(r"([^aeiouy]|qu)ies$", r"\1y")
    english.singular(r"(s)eries$", r"\1eries")
    english.singular(r"(m)ovies$", r"\1ovie")
    english.singular(r"(x|ch|ss|sh)es$", r"\1")
    english.singular(r"^(m|l)ice$", r"\1ouse")
    english.singular(r"(bus)(es)?$", r"\1")
    english.singular(r"(o)es$", r"\1")
    english.singular(r"(shoe)s$", r"\1")
    english.singular(r"(cris|test)(is|es)$", r"\1is")
    english.singular(r"^(a)x[ie]s$", r"\1xis")
    english.singular(r"(octop|vir)(us|i)$", r"\1us")
    english.singular(r"(alias|status)(es)?$", r"\1")
    english.singular(r"^(ox)en", r"\1")
    english.singular(r"(vert|ind)ices$", r"\1ex")
    english.singular(r"(matr)ices$", r"\1ix")
    english.singular(r"(quiz)zes$", r"\1")
    english.singular(r"(database)s$", r"\1")
    for pair in (
        ("person", "people"),
        ("man", "men"),
        ("child", "children"),
        ("sex", "sexes"),
        ("move", "moves"),
        ("zombie", "zombies"),
    ):
        english.irregular(*pair)
    english.uncountable(
        "equipment",
        "information",
        "rice",
        "money",
        "species",
        "series",
        "fish",
        "sheep",
        "jeans",
        "police",
    )
    return english


# The default English rules of lib/active_support/inflections.rb.
RAILS_ENGLISH = _english()


def rails_pluralize(word):
    """ActiveSupport's ``"word".pluralize`` with the default English rules."""
    return RAILS_ENGLISH.pluralize(word)


def rails_singularize(word):
    """ActiveSupport's ``"word".singularize`` with the default English rules."""
    return RAILS_ENGLISH.singularize(word)


def rails_underscore(name):
    """ActiveSupport's ``underscore`` without acronyms."""
    return RAILS_ENGLISH.underscore(name)


def rails_table_name(class_name):
    """ActiveRecord's default table name with the default English rules."""
    return RAILS_ENGLISH.table_name(class_name)


@dataclass(frozen=True)
class RubyClass:
    """A Ruby class: its constant path, written superclass and the
    ActiveRecord settings of its body."""

    file: str
    class_id: str | None
    path: str  # A::B::C
    superclass: str | None  # as written, e.g. ApplicationRecord, ::Base
    table_name: str | None  # self.table_name = literal
    abstract: bool
    naming: bool  # assigns table_name_prefix, _suffix or pluralize_table_names
    nesting: tuple[str, ...]  # Module.nesting outside the class, outermost first
    line: int
    column: int


@dataclass(frozen=True)
class RubyAccess:
    file: str
    caller_id: str | None
    constant: str  # as written: User, Admin::User
    nesting: tuple[str, ...]  # Module.nesting at the call, outermost first
    reads: bool
    writes: bool
    line: int
    column: int


ACTIVE_RECORD_READS = {
    "all",
    "find",
    "find_by",
    "find_by!",
    "find_by_sql",
    "where",
    "first",
    "first!",
    "last",
    "last!",
    "take",
    "take!",
    "count",
    "exists?",
    "pluck",
    "pick",
    "ids",
    "order",
    "limit",
    "offset",
    "includes",
    "eager_load",
    "preload",
    "joins",
    "left_joins",
    "left_outer_joins",
    "select",
    "sum",
    "average",
    "minimum",
    "maximum",
    "find_each",
    "find_in_batches",
    "in_batches",
    "distinct",
    "group",
    "having",
    "none",
    "count_by_sql",
}
ACTIVE_RECORD_WRITES = {
    "create",
    "create!",
    "insert",
    "insert!",
    "insert_all",
    "insert_all!",
    "upsert",
    "upsert_all",
    "update",
    "update!",
    "update_all",
    "delete",
    "delete_all",
    "delete_by",
    "destroy",
    "destroy!",
    "destroy_all",
    "destroy_by",
    "update_counters",
    "increment_counter",
    "decrement_counter",
}
ACTIVE_RECORD_READ_WRITES = {
    "find_or_create_by",
    "find_or_create_by!",
    "create_or_find_by",
    "create_or_find_by!",
    "find_or_initialize_by",
}


def _ruby_literal(node, content):
    """The text of a plain string (no interpolation) or simple symbol."""
    if node is None:
        return None
    if node.type == "simple_symbol":
        return _text(node, content)[1:]
    if node.type == "string":
        if any(c.type == "interpolation" for c in node.named_children):
            return None
        return "".join(
            _text(c, content) for c in node.named_children if c.type == "string_content"
        )
    return None


def _ruby_path(node, content):
    if node is None:
        return None
    if node.type == "constant":
        return _text(node, content)
    if node.type == "scope_resolution":
        scope = node.child_by_field_name("scope")
        name = _text(node.child_by_field_name("name"), content)
        if scope is None:
            return "::" + name
        head = _ruby_path(scope, content)
        return None if head is None else f"{head}::{name}"
    return None


def extract_ruby_models(tree, content, file, definitions):
    """(classes, table prefixes, accesses, schema tables) of one Ruby file:
    each class with its superclass and ActiveRecord settings, modules and
    classes whose ``self.table_name_prefix`` returns a literal,
    ``Constant.method`` calls of ActiveRecord query and persistence methods,
    and ``create_table`` and Scenic ``create_view`` calls of a file named
    ``*schema.rb`` under ``db/``."""
    classes, prefixes, accesses, tables = [], {}, [], []
    schema = file.startswith("db/") or "/db/" in file
    schema = schema and file.rpartition("/")[2].endswith("schema.rb")

    def walk(node, nesting):
        for child in node.named_children:
            if child.type in ("class", "module"):
                written = _ruby_path(child.child_by_field_name("name"), content)
                if written is None:
                    continue
                if written.startswith("::"):
                    path = written[2:]
                else:
                    path = f"{nesting[-1]}::{written}" if nesting else written
                body = next(
                    (c for c in child.named_children if c.type == "body_statement"),
                    None,
                )
                prefix = _table_name_prefix(body, content)
                if prefix is not None:
                    prefixes[path] = prefix
                if child.type == "module":
                    if body is not None:
                        walk(body, (*nesting, path))
                    continue
                superclass = child.child_by_field_name("superclass")
                table, abstract, naming = None, False, False
                for statement in body.named_children if body is not None else ():
                    if statement.type == "assignment":
                        left = statement.child_by_field_name("left")
                        if (
                            left is not None
                            and left.type == "call"
                            and _text(left.child_by_field_name("receiver"), content)
                            == "self"
                        ):
                            setting = _text(left.child_by_field_name("method"), content)
                            right = statement.child_by_field_name("right")
                            if setting == "table_name":
                                table = _ruby_literal(right, content) or PLACEHOLDER
                            elif setting == "abstract_class":
                                abstract = _text(right, content) == "true"
                            elif (
                                setting == "table_name_prefix"
                                and _ruby_literal(right, content) is not None
                            ):
                                prefixes[path] = _ruby_literal(right, content)
                            elif setting in NAMING_SETTINGS:
                                naming = True
                    elif (
                        statement.type in ("identifier", "call")
                        and _text(statement, content) == "primary_abstract_class"
                    ):
                        abstract = True
                classes.append(
                    RubyClass(
                        file,
                        _innermost(
                            definitions, file, child.child_by_field_name("name")
                        ),
                        path,
                        _ruby_path(superclass.named_children[0], content)
                        if superclass is not None and superclass.named_children
                        else None,
                        table,
                        abstract,
                        naming,
                        nesting,
                        child.start_point.row + 1,
                        child.start_point.column,
                    )
                )
                if body is not None:
                    walk(body, (*nesting, path))
            else:
                visit(child, nesting)
                walk(child, nesting)

    def visit(node, nesting):
        if node.type != "call" or node.child_by_field_name("method") is None:
            return  # ``x.(args)`` calls ``call`` and names no method.
        method = _text(node.child_by_field_name("method"), content)
        receiver = node.child_by_field_name("receiver")
        if schema and receiver is None and method in ("create_table", "create_view"):
            arguments = node.child_by_field_name("arguments")
            first = arguments.named_children[0] if arguments is not None else None
            name = _ruby_literal(first, content)
            if name:
                tables.append(
                    (table_key(name.rpartition(".")[2]), node.start_point.row + 1)
                )
            return
        if receiver is None or receiver.type not in ("constant", "scope_resolution"):
            return
        reads = method in ACTIVE_RECORD_READS | ACTIVE_RECORD_READ_WRITES
        writes = method in ACTIVE_RECORD_WRITES | ACTIVE_RECORD_READ_WRITES
        constant = _ruby_path(receiver, content)
        if (reads or writes) and constant:
            accesses.append(
                RubyAccess(
                    file,
                    _innermost(definitions, file, node),
                    constant,
                    nesting,
                    reads,
                    writes,
                    node.start_point.row + 1,
                    node.start_point.column,
                )
            )

    walk(tree.root_node, ())
    return classes, prefixes, accesses, tables


def _table_name_prefix(body, content):
    for node in body.named_children if body is not None else ():
        if (
            node.type == "singleton_method"
            and _text(node.child_by_field_name("name"), content) == "table_name_prefix"
        ):
            inner = next(
                (c for c in node.named_children if c.type == "body_statement"), None
            )
            values = [
                c
                for c in (inner.named_children if inner else ())
                if c.type != "comment"
            ]
            if len(values) == 1:
                return _ruby_literal(values[0], content)
    return None


NAMING_SETTINGS = {"table_name_prefix", "table_name_suffix", "pluralize_table_names"}


def resolve_active_record(classes, prefixes, overridden=False, inflections=None):
    """({class path: (table, how)}, unresolved paths) of the concrete
    ActiveRecord models, how
    being "explicit" (``self.table_name``), "default" or "inherited" (an STI
    subclass sharing its base class's table), and the models whose name
    the code does not fix: a table_name that is not a literal, or naming
    settings (``table_name_prefix``, ``table_name_suffix``,
    ``pluralize_table_names``) on the model's chain or, with ``overridden``,
    in the application's configuration. A superclass resolves to a
    class of the repository by Ruby's lexical constant lookup
    (``resolve_ruby_constant``); models are the classes whose chain reaches
    ``ActiveRecord::Base``."""
    inflections = inflections or RAILS_ENGLISH
    by_path = {}
    for c in classes:
        by_path.setdefault(c.path, []).append(c)

    namespaces = ruby_namespaces(by_path)

    def parent(c):
        written = c.superclass
        if written is None or written.lstrip(":") == "ActiveRecord::Base":
            return None
        return resolve_ruby_constant(written, c.nesting, by_path, namespaces)

    # A class may be reopened in several files: its declarations agree on
    # the superclass and table name, or the class is left out.
    single = {}
    for p, cs in by_path.items():
        written = {c.superclass for c in cs if c.superclass}
        names = {c.table_name for c in cs if c.table_name}
        if len(written) > 1 or len(names) > 1:
            continue
        first = next((c for c in cs if c.superclass), cs[0])
        single[p] = replace(
            first,
            table_name=next(iter(names), None),
            abstract=any(c.abstract for c in cs),
            naming=any(c.naming for c in cs),
        )
    chain_cache = {}

    def chain(path, seen=()):
        """The model's ancestors up to ActiveRecord::Base, or None."""
        if path in chain_cache:
            return chain_cache[path]
        c = single.get(path)
        result = None
        if c is not None and path not in seen:
            if c.superclass and c.superclass.lstrip(":") == "ActiveRecord::Base":
                result = [path]
            else:
                up = parent(c)
                if up is not None:
                    rest = chain(up, (*seen, path))
                    result = None if rest is None else [path, *rest]
        chain_cache[path] = result
        return result

    def is_model(path):
        return path in single and chain(path) is not None

    def class_prefix(path):
        """A model's table_name_prefix: its own or the nearest
        superclass's (a class attribute, or a ``self.table_name_prefix``
        method), else none."""
        return next((prefixes[a] for a in chain(path) if a in prefixes), "")

    tables, skipped = {}, []
    for path, c in sorted(single.items()):
        ancestors = chain(path)
        if ancestors is None or c.abstract:
            continue
        # ActiveRecord's base_class: the first class up the chain whose
        # superclass is ActiveRecord::Base or abstract.
        base = next(
            a
            for i, a in enumerate(ancestors)
            if i + 1 == len(ancestors) or single[ancestors[i + 1]].abstract
        )
        if c.table_name and c.table_name != PLACEHOLDER:
            tables[path] = (table_key(c.table_name.rpartition(".")[2]), "explicit")
            continue
        if base != path:
            tables[path] = (base, "inherited")
            continue
        if (
            c.table_name == PLACEHOLDER
            or overridden
            or any(single[a].naming for a in ancestors)
        ):
            skipped.append(path)
            continue
        name = inflections.table_name(path)
        # compute_table_name: a class nested in a concrete model is prefixed
        # with that model's singular table name.
        module = path.split("::")[:-1]
        outer = "::".join(module)
        if module and is_model(outer) and not single[outer].abstract:
            tables[path] = ((outer, name), "nested")
            continue
        # full_table_name_prefix: the table_name_prefix of the innermost
        # enclosing module or class that responds to it (a module defining
        # it, or an ActiveRecord class), else the class's own, which a
        # class inherits from its superclasses.
        prefix = None
        while module:
            enclosing = "::".join(module)
            if is_model(enclosing):
                prefix = class_prefix(enclosing)
                break
            if enclosing in prefixes:
                prefix = prefixes[enclosing]
                break
            module.pop()
        if prefix is None:
            prefix = class_prefix(path)
        tables[path] = (table_key(prefix + name), "default")
    # Inherited and nested names refer to other models' tables.
    resolved = {}

    def table_of(path, depth=0):
        if path in resolved or depth > 20:
            return resolved.get(path)
        entry = tables.get(path)
        if entry is None:
            return None
        value, how = entry
        if how == "inherited":
            inner = table_of(value, depth + 1)
            result = None if inner is None else (inner[0], how)
        elif how == "nested":
            outer, name = value
            inner = table_of(outer, depth + 1)
            singular = inflections.singularize(inner[0]) if inner else None
            result = None if inner is None else (f"{singular}_{name}", "default")
        else:
            result = entry
        resolved[path] = result
        return result

    resolved_tables = {p: r for p in sorted(tables) if (r := table_of(p)) is not None}
    return resolved_tables, sorted(set(skipped) | (set(tables) - set(resolved_tables)))


def ruby_namespaces(paths):
    """Every class path and each of its enclosing constant paths."""
    found = set()
    for path in paths:
        parts = path.split("::")
        found.update("::".join(parts[: i + 1]) for i in range(len(parts)))
    return found


def resolve_ruby_constant(written, nesting, paths, namespaces=None):
    """The class path a constant names where it is written, as Ruby's
    lexical lookup finds it among ``paths``: under each scope of
    ``Module.nesting`` from the innermost out, then at the top level.
    ``User`` in ``module Admin`` is ``Admin::User`` when that class exists,
    else ``User``; in ``class Admin::Panel`` (one scope, Admin::Panel) it is
    ``Admin::Panel::User`` or ``User``, never ``Admin::User``; ``::User`` is
    top-level. For ``A::B`` the first segment is looked up and the rest
    follows it. Ancestors of the enclosing classes are not searched."""
    if written.startswith("::"):
        return written[2:] if written[2:] in paths else None
    if namespaces is None:
        namespaces = ruby_namespaces(paths)
    head, _, rest = written.partition("::")
    for cref in (*reversed(nesting), ""):
        start = f"{cref}::{head}" if cref else head
        if start in namespaces:
            candidate = f"{start}::{rest}" if rest else start
            return candidate if candidate in paths else None
    return None


def _descendants(node, kind):
    stack = [node]
    while stack:
        current = stack.pop()
        if current.type == kind:
            yield current
        stack.extend(reversed(current.named_children))


def _ruby_words(node, content):
    """The words of literal string, symbol and ``%w()`` arguments, or None
    when one is not literal."""
    words = []
    for argument in node.named_children if node is not None else ():
        if argument.type in ("string_array", "symbol_array", "array"):
            for item in argument.named_children:
                if item.type == "bare_string":
                    words.append(_text(item, content))
                else:
                    value = _ruby_literal(item, content)
                    if value is None:
                        return None
                    words.append(value)
            continue
        value = _ruby_literal(argument, content)
        if value is None:
            return None
        words.append(value)
    return words


def apply_rails_inflections(tree, content, inflections):
    """Applies the English ``ActiveSupport::Inflector.inflections`` blocks
    of one Ruby file to ``inflections``: ``acronym``, ``irregular`` and
    ``uncountable`` with literal words, and ``plural`` and ``singular``
    with a literal string rule (replaced where it first occurs, as Ruby's
    ``sub!`` does). Returns False when a block changes inflection in a way
    that is not read (regular expression rules, ``clear``, words that are
    not literal), True otherwise."""
    supported = True

    def visit(node):
        nonlocal supported
        if (
            node.type == "call"
            and _text(node.child_by_field_name("method"), content) == "inflections"
            and _ruby_path(node.child_by_field_name("receiver"), content)
            in ("ActiveSupport::Inflector", "::ActiveSupport::Inflector")
        ):
            arguments = _ruby_words(node.child_by_field_name("arguments"), content)
            block = node.child_by_field_name("block")
            if block is None or arguments not in ([], ["en"]):
                return
            parameters = block.child_by_field_name("parameters")
            names = [
                _text(c, content)
                for c in (parameters.named_children if parameters else ())
                if c.type == "identifier"
            ]
            if len(names) != 1:
                supported = False
                return
            for call in _descendants(block, "call"):
                if _text(call.child_by_field_name("receiver"), content) != names[0]:
                    continue
                method = _text(call.child_by_field_name("method"), content)
                words = _ruby_words(call.child_by_field_name("arguments"), content)
                if method in ("human",):
                    continue
                if words is None or method not in (
                    "acronym",
                    "irregular",
                    "uncountable",
                    "plural",
                    "singular",
                ):
                    supported = False
                elif method in ("plural", "singular") and len(words) == 2:
                    if "\\" in words[1]:
                        supported = False
                    else:
                        inflections.rule(method, *words)
                elif method == "acronym" and len(words) == 1:
                    inflections.acronym(words[0])
                elif method == "irregular" and len(words) == 2:
                    inflections.irregular(*words)
                elif method == "uncountable":
                    inflections.uncountable(*words)
                else:
                    supported = False
            return
        for child in node.named_children:
            visit(child)

    visit(tree.root_node)
    return supported


# GORM default table names come from GORM's own code
# (deepthought.analysis.adapters.frameworks.gorm.naming).


@dataclass(frozen=True)
class GoType:
    """A Go type as written: its package (the import path of a qualified
    name, None for the file's own package) and name, without pointers,
    slices and arrays."""

    package: str | None
    name: str


@dataclass(frozen=True)
class GormModel:
    file: str
    type_name: str
    how: str  # "embeds" (gorm.Model) or "migrated" (AutoMigrate) or "model"
    line: int
    column: int
    # The import path of a type named from another package (models.User).
    package: str | None = None


@dataclass(frozen=True)
class GormUse:
    file: str
    caller_id: str | None
    model: GoType
    reads: bool
    writes: bool
    line: int
    column: int
    # The chain's FROM clause from its Table and Joins calls
    # (``t0 as wsi LEFT JOIN t1 AS ws ON ...``), the models whose
    # ``TableName()`` it names in place of ``\x00<i>\x00``; None when a
    # Table or Joins argument is not read.
    tables: str | None = None
    table_models: tuple = ()
    # (declaration, index) when the model is a type parameter of the
    # declaration the call is in (a generic function, or a method of a
    # generic type: the type's name), bound where it is instantiated.
    generic: tuple | None = None
    # (line, 0-based column, line of the function's name or None, index)
    # of the parameter of the enclosing function the model value is, when
    # the value is a parameter: a helper saving whatever it is given, bound
    # at each call by the argument's type.
    parameter: tuple | None = None
    # (association path, line, column) of each association the chain's
    # Preload calls load (``("Orders", "Items")`` for ``"Orders.Items"``,
    # ``("*",)`` for clause.Associations).
    preloads: tuple = ()


def _go_parameter_at(value, content):
    """(line, 0-based column, line of the function's name or None, index
    among the parameters) of the parameter of the innermost enclosing
    function (declaration, method or literal) that identifier ``value``
    names, or None."""
    if value is None or value.type != "identifier":
        return None
    name = _text(value, content)
    node = value.parent
    while node is not None and node.type not in (
        "function_declaration",
        "method_declaration",
        "func_literal",
    ):
        node = node.parent
    if node is None:
        return None
    function_name = node.child_by_field_name("name")
    named_at = function_name.start_point.row + 1 if function_name else None
    parameters = node.child_by_field_name("parameters")
    index = 0
    for declaration in parameters.named_children if parameters is not None else ():
        if declaration.type not in (
            "parameter_declaration",
            "variadic_parameter_declaration",
        ):
            continue
        names = declaration.children_by_field_name("name")
        for child in names:
            if _text(child, content) == name:
                return (
                    child.start_point.row + 1,
                    child.start_point.column,
                    named_at,
                    index,
                )
            index += 1
        if not names:
            index += 1
    return None


def _go_type_parameters(node, content):
    """(declaration name, type parameter names) of the function or method
    declaration ``node`` is in: a function's own (``func F[M any]``), a
    method's as its receiver names them (``func (r *Repo[E]) Get()``, for
    the type ``Repo``); None outside one or without them."""
    declaration = next(
        (
            a
            for a in _ancestors(node)
            if a.type in ("function_declaration", "method_declaration")
        ),
        None,
    )
    if declaration is None:
        return None
    if declaration.type == "function_declaration":
        listed = declaration.child_by_field_name("type_parameters")
        if listed is None:
            return None
        names = [
            _text(name, content)
            for spec in listed.named_children
            if spec.type == "type_parameter_declaration"
            for name in spec.children_by_field_name("name")
        ]
        return _text(declaration.child_by_field_name("name"), content), names
    receiver = declaration.child_by_field_name("receiver")
    written = next(
        (
            c.child_by_field_name("type")
            for c in (receiver.named_children if receiver is not None else ())
            if c.type == "parameter_declaration"
        ),
        None,
    )
    if written is not None and written.type == "pointer_type":
        written = next(iter(written.named_children), None)
    if written is None or written.type != "generic_type":
        return None
    base = written.child_by_field_name("type")
    arguments = written.child_by_field_name("type_arguments")
    if base is None or arguments is None:
        return None
    return _text(base, content), [
        _text(a, content).strip() for a in arguments.named_children
    ]


GORM_READS = {"First", "Last", "Take", "Find", "FindInBatches", "FirstOrInit"}
GORM_WRITES = {"Create", "CreateInBatches", "Save", "Delete"}
GORM_READ_WRITES = {"FirstOrCreate"}
# Updates and UpdateColumns with no Model in the chain take their argument
# as the model (gorm's Updates: "if Statement.Model is nil, Model =
# values"), so a struct or a pointer to one names the table it writes.
GORM_VALUE_UPDATES = {"Updates", "UpdateColumns"}


def _go_chain_has_model(operand, content):
    """Whether the call chain ``operand`` continues calls Model or Table."""
    node = operand
    while node is not None and node.type == "call_expression":
        function = node.child_by_field_name("function")
        if function is None or function.type != "selector_expression":
            return False
        if _text(function.child_by_field_name("field"), content) in ("Model", "Table"):
            return True
        node = function.child_by_field_name("operand")
    return False


# Methods after Model(&T{}) in a chain that read or write T's table.
GORM_CHAIN_READS = GORM_READS | {"Count", "Pluck", "Scan", "Row", "Rows"}
GORM_CHAIN_WRITES = GORM_WRITES | {
    "Update",
    "Updates",
    "UpdateColumn",
    "UpdateColumns",
}


def _go_import_names(root, content):
    """{name used in the file: import path} of the file's imports."""
    names = {}
    for spec in _descendants(root, "import_spec"):
        if spec.parent is None or not any(
            a.type == "import_declaration" for a in _ancestors(spec)
        ):
            continue
        path = _go_string(spec.child_by_field_name("path"), content)
        if not path:
            continue
        alias = spec.child_by_field_name("name")
        if alias is not None:
            name = _text(alias, content)
            if name in ("_", "."):
                continue
        else:
            name = path.rstrip("/").rpartition("/")[2]
            # gopkg.in/yaml.v3 and example.com/x/v2 are used by their name.
            if re.fullmatch(r"v\d+", name) and "/" in path:
                name = path.rstrip("/").rsplit("/", 2)[-2]
            name = re.sub(r"\.v\d+$", "", name)
        names[name] = path
    return names


def _ancestors(node):
    node = node.parent
    while node is not None:
        yield node
        node = node.parent


def _go_type(node, content, imports):
    while node is not None and node.type in (
        "pointer_type",
        "slice_type",
        "array_type",
        "parenthesized_type",
    ):
        node = node.child_by_field_name("element") or (
            node.named_children[-1] if node.named_children else None
        )
    if node is None:
        return None
    if node.type == "type_identifier":
        return GoType(None, _text(node, content))
    if node.type == "qualified_type":
        package = imports.get(_text(node.child_by_field_name("package"), content))
        name = node.child_by_field_name("name")
        if package is None or name is None:
            return None
        return GoType(package, _text(name, content))
    return None


def _go_value_type(node, content, imports, variables):
    """The type of ``&T{}``, ``T{}``, ``[]T{}``, ``new(T)``,
    ``make([]T, n)`` or a variable of the function declared with one."""
    if node is None:
        return None
    if node.type == "unary_expression" and _text(
        node.child_by_field_name("operator"), content
    ) in ("&", "*"):
        return _go_value_type(
            node.child_by_field_name("operand"), content, imports, variables
        )
    if node.type == "parenthesized_expression" and node.named_children:
        return _go_value_type(node.named_children[0], content, imports, variables)
    if node.type == "composite_literal":
        return _go_type(node.child_by_field_name("type"), content, imports)
    if node.type == "call_expression":
        function = _text(node.child_by_field_name("function"), content)
        arguments = node.child_by_field_name("arguments")
        first = (
            arguments.named_children[0]
            if arguments and arguments.named_children
            else None
        )
        if function in ("new", "make") and first is not None:
            return _go_type(first, content, imports)
        return None
    if node.type == "identifier":
        return variables.get(_text(node, content))
    return None


def _go_table_model(node, content, imports, variables):
    """The model whose ``TableName()`` a ``Table`` argument calls:
    ``(&T{}).TableName()``, or such a call among ``fmt.Sprintf``'s
    arguments (``fmt.Sprintf("%s as t", (&T{}).TableName())``)."""
    if node is None or node.type != "call_expression":
        return None
    function = node.child_by_field_name("function")
    if function is None or function.type != "selector_expression":
        return None
    method = _text(function.child_by_field_name("field"), content)
    if method == "TableName":
        return _go_value_type(
            function.child_by_field_name("operand"), content, imports, variables
        )
    if method == "Sprintf":
        arguments = node.child_by_field_name("arguments")
        for value in arguments.named_children if arguments is not None else []:
            kind = _go_table_model(value, content, imports, variables)
            if kind is not None:
                return kind
    return None


def _go_variables(function, content, imports):
    """{name: type} of a function's parameters and of the locals it
    declares with a type or a typed value; a name declared twice with
    different types gives none."""
    found = {}

    def add(name, kind):
        if kind is None:
            return
        if name in found and found[name] != kind:
            found[name] = None
        else:
            found.setdefault(name, kind)

    # Parameters, variadic ones too (records ...Usage: a []Usage).
    for node in [
        *_descendants(function, "parameter_declaration"),
        *_descendants(function, "variadic_parameter_declaration"),
    ]:
        kind = _go_type(node.child_by_field_name("type"), content, imports)
        for child in node.named_children:
            if child.type == "identifier":
                add(_text(child, content), kind)
    for node in _descendants(function, "var_spec"):
        written = node.child_by_field_name("type")
        values = node.child_by_field_name("value")
        names = [c for c in node.named_children if c.type == "identifier"]
        if written is not None:
            kind = _go_type(written, content, imports)
            for name in names:
                add(_text(name, content), kind)
        elif values is not None and len(values.named_children) == len(names):
            for name, value in zip(names, values.named_children):
                add(_text(name, content), _go_value_type(value, content, imports, {}))
    for node in _descendants(function, "short_var_declaration"):
        left = node.child_by_field_name("left")
        right = node.child_by_field_name("right")
        if left is None or right is None:
            continue
        if len(left.named_children) == len(right.named_children):
            for name, value in zip(left.named_children, right.named_children):
                if name.type == "identifier":
                    add(
                        _text(name, content),
                        _go_value_type(value, content, imports, {}),
                    )
    # The element of a range over a slice or array variable of these:
    # for _, record := range records.
    for node in _descendants(function, "range_clause"):
        left = node.child_by_field_name("left")
        right = node.child_by_field_name("right")
        if left is None or right is None or right.type != "identifier":
            continue
        names = left.named_children
        if len(names) != 2 or names[1].type != "identifier":
            continue
        over = _go_slice_variable(function, _text(right, content), content)
        if over is not None:
            add(_text(names[1], content), _go_type(over, content, imports))
    return {k: v for k, v in found.items() if v is not None}


def _go_slice_variable(function, name, content):
    """The element type node of the parameter or local ``name`` of a
    function declared as a slice or array (``records []T``, ``records
    ...T``, ``var records []T``); else None."""
    for node in [
        *_descendants(function, "parameter_declaration"),
        *_descendants(function, "variadic_parameter_declaration"),
        *_descendants(function, "var_spec"),
    ]:
        if not any(
            child.type == "identifier" and _text(child, content) == name
            for child in node.named_children
        ):
            continue
        written = node.child_by_field_name("type")
        if written is None:
            return None
        if node.type == "variadic_parameter_declaration":
            return written
        if written.type in ("slice_type", "array_type"):
            return written.child_by_field_name("element")
        return None
    return None


# NamingStrategy settings that change GORM's column names (ColumnName's
# toDBName): table settings (SingularTable, TablePrefix) do not.
GORM_COLUMN_NAMING = {"NoLowerCase", "NameReplacer"}


def gorm_column_naming(tree, content):
    """Whether a file configures a NamingStrategy that may rename columns:
    one that is not a ``schema.NamingStrategy{...}`` literal, or one setting
    NoLowerCase or NameReplacer."""
    for element in _descendants(tree.root_node, "keyed_element"):
        children = element.named_children
        if len(children) < 2 or _text(children[0], content) != "NamingStrategy":
            continue
        value = children[1]
        if value.type == "literal_element" and value.named_children:
            value = value.named_children[0]
        written = (
            value.child_by_field_name("type")
            if value.type == "composite_literal"
            else None
        )
        if written is None or _text(written, content).rpartition(".")[2] != (
            "NamingStrategy"
        ):
            return True
        body = value.child_by_field_name("body")
        for keyed in _descendants(body, "keyed_element") if body else ():
            if keyed.named_children and _text(keyed.named_children[0], content) in (
                GORM_COLUMN_NAMING
            ):
                return True
    return False


def extract_gorm(tree, content, file, definitions, checked=None):
    """(models, uses, naming) of one Go file. In a file importing
    gorm.io/gorm: structs that embed ``gorm.Model``, types passed to
    ``AutoMigrate`` or ``Model``, and whether the file configures a
    ``NamingStrategy``. In any file: the GORM-named calls whose model
    argument has a known type (the caller keeps those of GORM models).
    ``checked`` maps (file, line, column) of a method name to the Go type
    checker's call fact (go_facts.GoCall): a model argument the syntax does
    not type (a function's result, a field) takes its static type."""
    root = tree.root_node
    checked = checked or {}

    def checked_type(call, function):
        name = function.child_by_field_name("field")
        fact = checked.get((file, name.start_point.row + 1, name.start_point.column))
        if fact is None:
            return None
        if fact.types and fact.types[0] is not None:
            return GoType(*fact.types[0])
        if fact.type_parameters and fact.type_parameters[0]:
            return GoType(None, fact.type_parameters[0])
        return None

    imports = _go_import_names(root, content)
    gorm = {n for n, p in imports.items() if p == "gorm.io/gorm"}
    models, uses = [], []
    naming = any(
        _text(k, content) == "NamingStrategy"
        for k in _descendants(root, "keyed_element")
        for k in k.named_children[:1]
    )
    for spec in _descendants(root, "type_spec"):
        body = spec.child_by_field_name("type")
        if body is None or body.type != "struct_type":
            continue
        for field in _descendants(body, "field_declaration"):
            if field.parent is None or field.parent.parent != body:
                continue
            written = field.child_by_field_name("type")
            if (
                field.child_by_field_name("name") is None
                and written is not None
                and written.type == "qualified_type"
                and _text(written.child_by_field_name("package"), content) in gorm
                and _text(written.child_by_field_name("name"), content) == "Model"
            ):
                name = spec.child_by_field_name("name")
                models.append(
                    GormModel(
                        file,
                        _text(name, content),
                        "embeds",
                        name.start_point.row + 1,
                        name.start_point.column,
                    )
                )
    scopes = {}

    def variables(node):
        function = next(
            (
                a
                for a in _ancestors(node)
                if a.type
                in ("function_declaration", "method_declaration", "func_literal")
            ),
            None,
        )
        if function is None:
            return {}
        if function.id not in scopes:
            # A closure sees its enclosing functions' variables too.
            outer = variables(function)
            scopes[function.id] = {**outer, **_go_variables(function, content, imports)}
        return scopes[function.id]

    def chain_after(call):
        """The methods called on ``call``'s result, in order, up to an
        ``Association``."""
        chain = []
        node = call
        while (
            node.parent is not None
            and node.parent.type == "selector_expression"
            and node.parent.parent is not None
            and node.parent.parent.type == "call_expression"
        ):
            link = _text(node.parent.child_by_field_name("field"), content)
            if link == "Association":
                break
            chain.append(link)
            node = node.parent.parent
        return chain

    def chain_model(node):
        """The model a call chain names before ``node`` (``Model(&T{})``,
        ``Table((&T{}).TableName())``), walking down its receivers."""
        seen = set()
        while node is not None and node.type == "call_expression":
            inner = helper_chain(node)
            if inner is not None and inner.id not in seen:
                seen.add(inner.id)
                node = inner
                continue
            function = node.child_by_field_name("function")
            if function is None or function.type != "selector_expression":
                return None
            method = _text(function.child_by_field_name("field"), content)
            arguments = node.child_by_field_name("arguments")
            values = arguments.named_children if arguments is not None else []
            if method in ("Model", "Table") and values:
                kind = (
                    _go_value_type(values[0], content, imports, variables(node))
                    if method == "Model"
                    else _go_table_model(values[0], content, imports, variables(node))
                )
                if kind is not None:
                    return kind
            node = function.child_by_field_name("operand")
        return None

    # Per function: a variable that holds a chain with a model
    # (q := db.Table((&T{}).TableName()).Where(...)); the chains continued on
    # it (q = q.Where(...); q.Find(&r)) read or write that model's table.
    chained = {}

    def chain_variables(node):
        function = next(
            (
                a
                for a in _ancestors(node)
                if a.type
                in ("function_declaration", "method_declaration", "func_literal")
            ),
            None,
        )
        if function is None:
            return {}
        if function.id not in chained:
            found = {}
            for assign in [
                *_descendants(function, "short_var_declaration"),
                *_descendants(function, "assignment_statement"),
            ]:
                left = assign.child_by_field_name("left")
                right = assign.child_by_field_name("right")
                if left is None or right is None:
                    continue
                if len(left.named_children) != 1 or len(right.named_children) != 1:
                    continue
                name, value = left.named_children[0], right.named_children[0]
                if name.type != "identifier":
                    continue
                kind = chain_model(value)
                if kind is None:
                    # q = q.Where(...): the model the variable already has.
                    base = value
                    while base is not None and base.type == "call_expression":
                        selector = base.child_by_field_name("function")
                        if selector is None or selector.type != "selector_expression":
                            base = None
                            break
                        base = selector.child_by_field_name("operand")
                    if (
                        base is not None
                        and base.type == "identifier"
                        and _text(base, content) == _text(name, content)
                    ):
                        continue
                key = _text(name, content)
                if key in found and found[key] != kind:
                    found[key] = None
                else:
                    found[key] = kind
            chained[function.id] = {k: v for k, v in found.items() if v is not None}
        return chained[function.id]

    # Functions of this file that return one chain (func q(db) *gorm.DB {
    # return db.Table(...).Joins(...) }): a chain continued on their result
    # is that chain.
    helpers = {}
    for declared in _descendants(root, "function_declaration"):
        returned = []
        for statement in _descendants(declared, "return_statement"):
            values = [
                v
                for c in statement.named_children
                for v in (c.named_children if c.type == "expression_list" else [c])
            ]
            returned.append(values[0] if len(values) == 1 else None)
        if len(returned) == 1 and returned[0] is not None:
            helpers[_text(declared.child_by_field_name("name"), content)] = returned[0]

    def helper_chain(node):
        """The chain a call of a helper of this file returns, else None."""
        if node is None or node.type != "call_expression":
            return None
        function = node.child_by_field_name("function")
        if function is None or function.type != "identifier":
            return None
        found = helpers.get(_text(function, content))
        return found if found is not None and found.type == "call_expression" else None

    def render(node, models):
        """SQL text of a Table or Joins argument: string literals,
        ``fmt.Sprintf`` with ``%s`` verbs, and ``(&T{}).TableName()`` (a
        ``\x00<i>\x00`` mark for ``models[i]``); None otherwise."""
        if node is None:
            return None
        if node.type in ("interpreted_string_literal", "raw_string_literal"):
            text = _go_string(node, content)
            return None if text is None or PLACEHOLDER in text else text
        if node.type != "call_expression":
            return None
        function = node.child_by_field_name("function")
        if function is None or function.type != "selector_expression":
            return None
        method = _text(function.child_by_field_name("field"), content)
        arguments = node.child_by_field_name("arguments")
        values = arguments.named_children if arguments is not None else []
        if method == "TableName" and not values:
            kind = _go_value_type(
                function.child_by_field_name("operand"),
                content,
                imports,
                variables(node),
            )
            if kind is None:
                return None
            models.append(kind)
            return f"\x00{len(models) - 1}\x00"
        if method == "Sprintf" and values:
            pattern = render(values[0], models)
            if pattern is None or re.search(r"%[^s%]", pattern):
                return None
            parts = pattern.replace("%%", "\x01").split("%s")
            if len(parts) != len(values):
                return None
            text = parts[0]
            for value, part in zip(values[1:], parts[1:]):
                shown = render(value, models)
                if shown is None:
                    return None
                text += shown + part
            return text.replace("\x01", "%")
        return None

    def chain_tables(call):
        """(FROM clause, models) of the whole chain ``call`` is in, from
        its Table and Joins calls, through a helper's chain; (None, ())
        when it has no Table or one of them is not read."""
        top = call
        while (
            top.parent is not None
            and top.parent.type == "selector_expression"
            and top.parent.parent is not None
            and top.parent.parent.type == "call_expression"
        ):
            top = top.parent.parent
        models, table, joins, node, seen = [], None, [], top, set()
        while node is not None and node.type == "call_expression":
            inner = helper_chain(node)
            if inner is not None and inner.id not in seen:
                seen.add(inner.id)
                node = inner
                continue
            function = node.child_by_field_name("function")
            if function is None or function.type != "selector_expression":
                break
            method = _text(function.child_by_field_name("field"), content)
            arguments = node.child_by_field_name("arguments")
            values = arguments.named_children if arguments is not None else []
            if method in ("Table", "Joins"):
                shown = render(values[0], models) if values else None
                if shown is None:
                    return None, ()
                if method == "Table":
                    table = shown
                else:
                    joins.insert(0, shown)
            node = function.child_by_field_name("operand")
        if table is None:
            return None, ()
        return " ".join([table, *joins]), tuple(models)

    def chain_preloads(call):
        """The associations the Preload calls of the whole chain ``call``
        is in name (GORM loads each with the chain's rows)."""
        top = call
        while (
            top.parent is not None
            and top.parent.type == "selector_expression"
            and top.parent.parent is not None
            and top.parent.parent.type == "call_expression"
        ):
            top = top.parent.parent
        found, node = [], top
        while node is not None and node.type == "call_expression":
            function = node.child_by_field_name("function")
            if function is None or function.type != "selector_expression":
                break
            if _text(function.child_by_field_name("field"), content) == "Preload":
                arguments = node.child_by_field_name("arguments")
                first = (
                    arguments.named_children[0]
                    if arguments is not None and arguments.named_children
                    else None
                )
                at = (
                    (first.start_point.row + 1, first.start_point.column)
                    if first is not None
                    else None
                )
                if first is not None and first.type in (
                    "interpreted_string_literal",
                    "raw_string_literal",
                ):
                    text = _text(first, content)[1:-1]
                    if text:
                        found.append((tuple(text.split(".")), *at))
                elif (
                    first is not None
                    and first.type == "selector_expression"
                    and _text(first.child_by_field_name("field"), content)
                    == "Associations"
                ):
                    found.append((("*",), *at))
            node = function.child_by_field_name("operand")
        return tuple(reversed(found))

    for call in _descendants(root, "call_expression"):
        function = call.child_by_field_name("function")
        if function is None or function.type != "selector_expression":
            continue
        method = _text(function.child_by_field_name("field"), content)
        arguments = call.child_by_field_name("arguments")
        values = arguments.named_children if arguments is not None else []
        operand = function.child_by_field_name("operand")
        parameter = None
        held = (
            chain_variables(call).get(_text(operand, content))
            if operand is not None and operand.type == "identifier"
            else None
        )
        helped = helper_chain(operand)
        if helped is not None and held is None:
            # The first call on a helper's chain: the helper's model.
            held = chain_model(helped)
        if held is not None and method not in ("Model", "Table"):
            # The first call of a chain continued on a variable holding a
            # model's chain, and the calls after it.
            kind = held
            chain = [method, *chain_after(call)]
            reads = any(m in GORM_CHAIN_READS | GORM_READ_WRITES for m in chain)
            writes = any(m in GORM_CHAIN_WRITES | GORM_READ_WRITES for m in chain)
        elif method == "Table":
            kind = (
                _go_table_model(values[0], content, imports, variables(call))
                if values
                else None
            )
            if kind is None:
                continue
            chain = chain_after(call)
            reads = any(m in GORM_CHAIN_READS | GORM_READ_WRITES for m in chain)
            writes = any(m in GORM_CHAIN_WRITES | GORM_READ_WRITES for m in chain)
        elif method == "AutoMigrate" and gorm:
            for value in values:
                kind = _go_value_type(value, content, imports, {})
                if kind is not None:
                    models.append(
                        GormModel(
                            file,
                            kind.name,
                            "migrated",
                            value.start_point.row + 1,
                            value.start_point.column,
                            kind.package,
                        )
                    )
            continue
        elif method == "Model":
            kind = (
                _go_value_type(values[0], content, imports, variables(call))
                or checked_type(call, function)
                if values
                else None
            )
            if kind is None:
                continue
            chain = chain_after(call)
            reads = any(m in GORM_CHAIN_READS | GORM_READ_WRITES for m in chain)
            writes = any(m in GORM_CHAIN_WRITES | GORM_READ_WRITES for m in chain)
            if gorm:
                models.append(
                    GormModel(
                        file,
                        kind.name,
                        "model",
                        call.start_point.row + 1,
                        call.start_point.column,
                        kind.package,
                    )
                )
        elif method in GORM_READS | GORM_WRITES | GORM_READ_WRITES or (
            method in GORM_VALUE_UPDATES and not _go_chain_has_model(operand, content)
        ):
            kind = (
                _go_value_type(values[0], content, imports, variables(call))
                or checked_type(call, function)
                if values
                else None
            )
            parameter = _go_parameter_at(values[0], content) if values else None
            if kind is None and parameter is not None:
                kind = GoType(None, _text(values[0], content))
            if kind is None:
                continue
            reads = method in GORM_READS | GORM_READ_WRITES
            writes = method in GORM_WRITES | GORM_READ_WRITES | GORM_VALUE_UPDATES
        else:
            continue
        # A chain that neither reads nor writes (q := db.Table(...).Where(...))
        # still names its model, for the columns its strings name.
        tables, table_models = chain_tables(call)
        generic = None
        if kind.package is None:
            declared = _go_type_parameters(call, content)
            if declared is not None and kind.name in declared[1]:
                generic = (declared[0], declared[1].index(kind.name))
        uses.append(
            GormUse(
                file,
                _innermost(definitions, file, call),
                kind,
                reads,
                writes,
                call.start_point.row + 1,
                call.start_point.column,
                tables,
                table_models,
                generic,
                parameter,
                chain_preloads(call) if reads else (),
            )
        )
    return models, uses, naming


# Drizzle ORM (TypeScript and JavaScript) -------------------------------------

DRIZZLE_CORES = {
    "drizzle-orm/pg-core": ("pgTable", "pgTableCreator", "pgSchema"),
    "drizzle-orm/mysql-core": ("mysqlTable", "mysqlTableCreator", "mysqlSchema"),
    "drizzle-orm/sqlite-core": ("sqliteTable", "sqliteTableCreator", None),
    "drizzle-orm/singlestore-core": (
        "singlestoreTable",
        "singlestoreTableCreator",
        "singlestoreSchema",
    ),
}
DRIZZLE_READS = {"from", "innerJoin", "leftJoin", "rightJoin", "fullJoin", "crossJoin"}
DRIZZLE_WRITES = {"insert", "update", "delete"}
DRIZZLE_QUERY_READS = {"findMany", "findFirst"}


@dataclass(frozen=True)
class DrizzleTable:
    """A table a Drizzle constructor declares and the variable that holds
    it; ``table`` is PLACEHOLDER when the name is not fixed."""

    file: str
    variable: str
    table: str
    exported: bool
    line: int
    column: int
    # Each column property: (key, column name as written or None, line,
    # column of the key, (line, column) of the builder function's name when
    # the name is not written at the property); complete when every property
    # is one.
    columns: tuple = ()
    columns_complete: bool = False
    # (line, column) of each spread object's (or function's) name.
    spreads: tuple = ()


@dataclass(frozen=True)
class DrizzleRef:
    """How a use names a table: a variable of the file ("local"), an import
    (``module`` and the exported ``name``), a property of an imported object
    (``schema.users``, "member") or a relational query key
    (``db.query.<name>``, "query")."""

    how: str  # "local", "import", "member" or "query"
    name: str
    module: str | None


@dataclass(frozen=True)
class DrizzleUse:
    file: str
    caller_id: str | None
    ref: DrizzleRef
    reads: bool
    writes: bool
    line: int
    column: int
    # Where the table's name is written: the argument, the property of
    # ``schema.users`` or the query key of ``db.query.users``.
    ref_line: int = 0
    ref_column: int = 0
    # The column keys the call's objects name: (key, line, column) of each
    # key of ``values``/``set`` objects (writes) or of a relational query's
    # ``columns`` (reads); keys_complete when every column it names is one
    # (no spread, no object built elsewhere).
    keys: tuple[tuple[str, int, int], ...] = ()
    keys_complete: bool = False


@dataclass(frozen=True)
class ScriptModule:
    """A file's module links: named imports {local: (module, name)},
    namespace imports {local: module}, ``export * from`` modules and named
    re-exports {exported: (module, name)}."""

    imports: dict
    namespaces: dict
    star_exports: tuple
    re_exports: dict


def script_module(root, content):
    imports, namespaces, stars, re_exports = {}, {}, [], {}
    for node in root.named_children:
        source = _script_string(node.child_by_field_name("source"), content)
        if source is None:
            continue
        if node.type == "import_statement":
            for clause in node.named_children:
                if clause.type != "import_clause":
                    continue
                for part in clause.named_children:
                    if part.type == "namespace_import":
                        names = [
                            c for c in part.named_children if c.type == "identifier"
                        ]
                        if names:
                            namespaces[_text(names[0], content)] = source
                    elif part.type == "named_imports":
                        for spec in part.named_children:
                            if spec.type != "import_specifier":
                                continue
                            name = _text(spec.child_by_field_name("name"), content)
                            alias = spec.child_by_field_name("alias")
                            local = _text(alias, content) if alias is not None else name
                            imports[local] = (source, name)
        elif node.type == "export_statement":
            clause = next(
                (c for c in node.named_children if c.type == "export_clause"), None
            )
            if clause is None:
                if not any(c.type == "namespace_export" for c in node.named_children):
                    stars.append(source)
                continue
            for spec in clause.named_children:
                if spec.type != "export_specifier":
                    continue
                name = _text(spec.child_by_field_name("name"), content)
                alias = spec.child_by_field_name("alias")
                re_exports[_text(alias, content) if alias is not None else name] = (
                    source,
                    name,
                )
    return ScriptModule(imports, namespaces, tuple(stars), re_exports)


def _drizzle_constructors(module, content, root):
    """{local callee: ("table", None) | ("creator", None) | ("schema", None)}
    for the Drizzle core functions the file imports."""
    found = {}
    for local, (source, name) in module.imports.items():
        names = DRIZZLE_CORES.get(source)
        if names is None:
            continue
        for kind, expected in zip(("table", "creator", "schema"), names):
            if expected is not None and name == expected:
                found[local] = kind
    return found


def _drizzle_creator(node, content):
    """The (prefix, suffix) of ``pgTableCreator((name) => `p_${name}`)``,
    or None when the arrow function does more than wrap its parameter."""
    if node is None or node.type != "arrow_function":
        return None
    parameter = node.child_by_field_name("parameter")
    if parameter is None:
        parameters = node.child_by_field_name("parameters")
        names = [
            c
            for c in (parameters.named_children if parameters else ())
            if c.type in ("identifier", "required_parameter")
        ]
        if len(names) != 1:
            return None
        parameter = names[0]
        if parameter.type == "required_parameter":
            parameter = parameter.child_by_field_name("pattern")
    name = _text(parameter, content)
    body = node.child_by_field_name("body")
    if body is None or body.type != "template_string":
        return None
    parts, seen = [], 0
    for child in body.named_children:
        if child.type == "string_fragment":
            parts.append(_text(child, content))
        elif child.type == "template_substitution":
            inner = child.named_children
            if len(inner) != 1 or _text(inner[0], content) != name or seen:
                return None
            seen += 1
            parts.append(None)
        else:
            return None
    if seen != 1:
        return None
    index = parts.index(None)
    return "".join(parts[:index]), "".join(parts[index + 1 :])


def extract_drizzle(tree, content, file, definitions):
    """(tables, uses) of one TypeScript or JavaScript file: variables
    holding a Drizzle table (``pgTable("name", ...)``, a schema's
    ``.table``, a ``*TableCreator`` that wraps the name in fixed text), and
    query-builder calls (``from``, joins, ``insert``, ``update``,
    ``delete``) or relational queries (``db.query.x.findMany``) naming a
    table by a variable."""
    root = tree.root_node
    module = script_module(root, content)
    constructors = _drizzle_constructors(module, content, root)
    tables, uses = [], []
    creators, schemas = {}, {}
    declarators = list(_descendants(root, "variable_declarator"))
    for declarator in declarators:
        value = declarator.child_by_field_name("value")
        name_node = declarator.child_by_field_name("name")
        if value is None or name_node is None or value.type != "call_expression":
            continue
        callee, receiver, args = _call_parts(value, content)
        if receiver is None and constructors.get(callee) == "creator":
            wrap = _drizzle_creator(args[0] if args else None, content)
            creators[_text(name_node, content)] = wrap
        elif receiver is None and constructors.get(callee) == "schema":
            schemas[_text(name_node, content)] = True
    for declarator in declarators:
        value = declarator.child_by_field_name("value")
        name_node = declarator.child_by_field_name("name")
        if value is None or name_node is None or name_node.type != "identifier":
            continue
        if value.type != "call_expression":
            continue
        callee, receiver, args = _call_parts(value, content)
        if receiver is None and constructors.get(callee) == "table":
            wrap = ("", "")
        elif receiver is None and callee in creators:
            wrap = creators[callee]
        elif (
            receiver is not None
            and callee == "table"
            and (
                (receiver.type == "identifier" and _text(receiver, content) in schemas)
                or (
                    receiver.type == "call_expression"
                    and constructors.get(_call_parts(receiver, content)[0]) == "schema"
                )
            )
        ):
            wrap = ("", "")
        else:
            continue
        written = _script_string(args[0], content) if args else None
        table = (
            PLACEHOLDER
            if written is None or wrap is None
            else table_key(wrap[0] + written + wrap[1])
        )
        statement = next(
            (
                a
                for a in _ancestors(declarator)
                if a.type in ("lexical_declaration", "variable_declaration")
            ),
            None,
        )
        exported = (
            statement is not None
            and statement.parent is not None
            and (statement.parent.type == "export_statement")
        )
        columns, complete, spreads = _drizzle_columns(
            args[1] if len(args) > 1 else None, content
        )
        tables.append(
            DrizzleTable(
                file,
                _text(name_node, content),
                table,
                exported,
                name_node.start_point.row + 1,
                name_node.start_point.column,
                columns,
                complete,
                spreads,
            )
        )
    local = {t.variable for t in tables}

    def reference(node):
        if node is None:
            return None
        if node.type == "identifier":
            name = _text(node, content)
            if name in local:
                return DrizzleRef("local", name, None)
            if name in module.imports:
                source, imported = module.imports[name]
                return DrizzleRef("import", imported, source)
            return None
        if node.type == "member_expression":
            target = node.child_by_field_name("object")
            if target is not None and target.type == "identifier":
                prop = _text(node.child_by_field_name("property"), content)
                source = module.namespaces.get(_text(target, content))
                if source is not None:
                    return DrizzleRef("import", prop, source)
                if _text(target, content) in module.imports:
                    # An imported object of tables (``export * as schema``).
                    return DrizzleRef("member", prop, None)
        return None

    for call in _descendants(root, "call_expression"):
        method, receiver, args = _call_parts(call, content)
        if receiver is None:
            continue
        if method in DRIZZLE_READS | DRIZZLE_WRITES:
            argument = args[0] if args else None
            ref = reference(argument)
            if ref is None:
                continue
            reads, writes = method in DRIZZLE_READS, method in DRIZZLE_WRITES
            written = (
                argument.child_by_field_name("property")
                if argument.type == "member_expression"
                else argument
            )
        elif method in DRIZZLE_QUERY_READS and receiver.type == "member_expression":
            query = receiver.child_by_field_name("object")
            if (
                query is None
                or query.type != "member_expression"
                or _text(query.child_by_field_name("property"), content) != "query"
            ):
                continue
            written = receiver.child_by_field_name("property")
            ref = DrizzleRef("query", _text(written, content), None)
            reads, writes = True, False
        else:
            continue
        where = _call_function(call).child_by_field_name("property")
        if writes:
            keys, keys_complete = _drizzle_written_keys(call, method, content)
        elif method in DRIZZLE_QUERY_READS:
            keys, keys_complete = _drizzle_query_keys(args, content)
        else:
            # Columns a select names are read through the table's
            # properties (``users.email``), which the index resolves.
            keys, keys_complete = (), True
        uses.append(
            DrizzleUse(
                file,
                _innermost(definitions, file, call),
                ref,
                reads,
                writes,
                # The method's own line: a chain starts lines earlier.
                where.start_point.row + 1,
                where.start_point.column,
                written.start_point.row + 1,
                written.start_point.column,
                keys,
                keys_complete,
            )
        )
    return tables, uses, module


def _object_keys(node, content):
    """(keys, complete) of an object literal: (key, line, column) of each
    property named by an identifier or string; complete False for a spread,
    a computed key or a node that is not an object literal."""
    if node is None or node.type != "object":
        return (), False
    keys, complete = [], True
    for item in node.named_children:
        if item.type == "comment":
            continue
        key = None
        if item.type == "shorthand_property_identifier":
            key = item
        elif item.type in ("pair", "method_definition"):
            key = item.child_by_field_name("key")
        if key is None or key.type not in (
            "property_identifier",
            "shorthand_property_identifier",
            "string",
        ):
            complete = False
            continue
        name = (
            _script_string(key, content)
            if key.type == "string"
            else _text(key, content)
        )
        if name is None:
            complete = False
            continue
        keys.append((name, key.start_point.row + 1, key.start_point.column))
    return tuple(keys), complete


def _drizzle_columns(node, content):
    """(columns, complete) of a Drizzle table's columns argument: an
    object literal, or an arrow function returning one (``(t) => ({...})``).
    Each column is (key, the name its builder is given or None, line,
    column of the key): the first argument of the call the property's
    value chain starts with (``text("email").notNull()``) when it is a
    string."""
    if node is not None and node.type == "arrow_function":
        body = node.child_by_field_name("body")
        while body is not None and body.type == "parenthesized_expression":
            body = body.named_children[0] if body.named_children else None
        node = body
    if node is None or node.type != "object":
        return (), False, ()
    columns, complete, spreads = [], True, []
    for item in node.named_children:
        if item.type == "comment":
            continue
        if item.type == "spread_element":
            # ``...timestamps`` or ``...softDeleteColumns()``: the columns
            # of an object declared elsewhere, found through the index.
            spread = item.named_children[0] if item.named_children else None
            if spread is not None and spread.type == "call_expression":
                spread = _call_function(spread)
            if spread is not None and spread.type == "identifier":
                spreads.append((spread.start_point.row + 1, spread.start_point.column))
            else:
                complete = False
            continue
        if item.type != "pair":
            complete = False
            continue
        key = item.child_by_field_name("key")
        if key is None or key.type not in ("property_identifier", "string"):
            complete = False
            continue
        name = (
            _script_string(key, content)
            if key.type == "string"
            else _text(key, content)
        )
        value = item.child_by_field_name("value")
        # The builder call a chain starts with.
        builder = value
        while builder is not None and builder.type == "call_expression":
            function = _call_function(builder)
            if function is None or function.type != "member_expression":
                break
            inner = function.child_by_field_name("object")
            if inner is None or inner.type != "call_expression":
                break
            builder = inner
        if name is None or builder is None or builder.type != "call_expression":
            complete = False
            continue
        written = _builder_name(builder, content)
        function = _call_function(builder)
        callee = (
            (function.start_point.row + 1, function.start_point.column)
            if written is None
            and function is not None
            and function.type == "identifier"
            else None
        )
        columns.append(
            (name, written, key.start_point.row + 1, key.start_point.column, callee)
        )
    return tuple(columns), complete, tuple(spreads)


def _declared_value(tree, line, column):
    """The value a variable or function declared with its name at (line,
    column) gives: the variable's initializer, or what the function (or
    an arrow function initializer) returns; None when there is not one."""
    for kind in ("variable_declarator", "function_declaration"):
        for node in _descendants(tree.root_node, kind):
            name = node.child_by_field_name("name")
            if name is None or (
                name.start_point.row + 1,
                name.start_point.column,
            ) != (line, column):
                continue
            value = (
                node.child_by_field_name("value")
                if node.type == "variable_declarator"
                else node
            )
            if value is not None and value.type in (
                "arrow_function",
                "function_declaration",
                "function_expression",
            ):
                body = value.child_by_field_name("body")
                if body is not None and body.type == "statement_block":
                    returns = [
                        c for c in body.named_children if c.type == "return_statement"
                    ]
                    body = (
                        returns[0].named_children[0]
                        if len(returns) == 1 and returns[0].named_children
                        else None
                    )
                while body is not None and body.type == "parenthesized_expression":
                    body = body.named_children[0] if body.named_children else None
                return body
            return value
    return None


def drizzle_spread_columns(tree, content, line, column):
    """(columns, complete, spreads) of the object of Drizzle columns a
    variable or function declared at (line, column) holds or returns, as
    _drizzle_columns gives them."""
    return _drizzle_columns(_declared_value(tree, line, column), content)


def _builder_name(builder, content):
    """The string a column builder call is given first, or None."""
    _, _, args = _call_parts(builder, content)
    if args and args[0].type in ("string", "template_string"):
        return _script_string(args[0], content)
    return None


def drizzle_helper_name(tree, content, line, column):
    """The column name a helper function declared at (line, column) gives
    its column: the function (``const createdAt = () =>
    timestamptz("created_at").notNull()``) returns a builder chain whose
    first call is given the name as a string; None otherwise."""
    body = _declared_value(tree, line, column)
    while body is not None and body.type == "call_expression":
        inner = _call_function(body)
        if inner is None or inner.type != "member_expression":
            break
        receiver = inner.child_by_field_name("object")
        if receiver is None or receiver.type != "call_expression":
            break
        body = receiver
    if body is None or body.type != "call_expression":
        return None
    return _builder_name(body, content)


def _chain_after(call, content):
    """(method, arguments) of each call chained after ``call``
    (``db.insert(t).values(...).onConflictDoUpdate(...)``)."""
    node = call
    while (
        node.parent is not None
        and node.parent.type == "member_expression"
        and node.parent.parent is not None
        and node.parent.parent.type == "call_expression"
    ):
        node = node.parent.parent
        method, _, args = _call_parts(node, content)
        yield method, args


def _drizzle_written_keys(call, method, content):
    """(keys, complete) of the columns an insert or update writes: the keys
    of its ``values`` objects (one, or an array of them), ``set`` object
    and ``onConflictDoUpdate``'s ``set``. A delete writes no column."""
    if method == "delete":
        return (), True
    keys, complete, seen = [], True, False
    for chained, args in _chain_after(call, content):
        objects = []
        if chained in ("values", "set"):
            argument = args[0] if args else None
            if argument is not None and argument.type == "array":
                objects = list(argument.named_children)
            else:
                objects = [argument]
            seen = True
        elif chained in ("onConflictDoUpdate", "onDuplicateKeyUpdate"):
            options = args[0] if args else None
            setting = [
                item.child_by_field_name("value")
                for item in (options.named_children if options else ())
                if item.type == "pair"
                and _text(item.child_by_field_name("key"), content) == "set"
            ]
            objects = setting
        for node in objects:
            found, whole = _object_keys(node, content)
            keys.extend(found)
            complete = complete and whole
    return tuple(keys), complete and seen


def _drizzle_query_keys(args, content):
    """(keys, complete) of the columns a relational query names by key:
    its ``columns`` object. A query that names columns another way (an
    object ``where`` or ``orderBy``, ``extras``, or options built
    elsewhere) is not complete; ``with`` relations are read by their own
    queries' tables."""
    if not args:
        return (), True
    found, complete = _object_keys(args[0], content)
    if not complete:
        return (), False
    keys = []
    for item in args[0].named_children:
        if item.type != "pair":
            continue
        name = _text(item.child_by_field_name("key"), content)
        value = item.child_by_field_name("value")
        if name == "columns":
            columns, whole = _object_keys(value, content)
            keys.extend(columns)
            complete = complete and whole
        elif name in ("where", "orderBy") and value.type not in (
            "arrow_function",
            "function_expression",
        ):
            complete = False
        elif name == "extras":
            complete = False
    return tuple(keys), complete


_SCRIPT_SUFFIXES = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")


def resolve_script_module(file, source, files):
    """The repository file a relative module specifier names from ``file``:
    the path itself, with a script suffix, a ``.js`` written for its
    ``.ts`` source, or its directory's index file; None for packages."""
    if not source.startswith("."):
        return None
    base = file.rpartition("/")[0]
    parts = [p for p in base.split("/") if p]
    for part in source.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if not parts:
                return None
            parts.pop()
        else:
            parts.append(part)
    return _script_file("/".join(parts), files)


def _script_file(path, files):
    """The repository file a module path names: the path itself, with a
    script suffix, a ``.js`` written for its ``.ts`` source, or its
    directory's index file."""
    stem = re.sub(r"\.(?:m|c)?js$|\.jsx$", "", path)
    candidates = [path, *(path + s for s in _SCRIPT_SUFFIXES)]
    candidates += [stem + s for s in _SCRIPT_SUFFIXES]
    candidates += [f"{path}/index{s}" for s in _SCRIPT_SUFFIXES]
    return next((c for c in candidates if c in files), None)


def _join(directory, relative):
    parts = [p for p in directory.split("/") if p]
    for part in relative.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if not parts:
                return None
            parts.pop()
        else:
            parts.append(part)
    return "/".join(parts)


def _strip_jsonc(text):
    """JSON text of a JSON-with-comments file (tsconfig.json): comments and
    trailing commas outside strings removed."""
    out, i, n = [], 0, len(text)
    while i < n:
        c = text[i]
        if c == '"':
            j = i + 1
            while j < n and text[j] != '"':
                j += 2 if text[j] == "\\" else 1
            out.append(text[i : j + 1])
            i = j + 1
        elif text.startswith("//", i):
            while i < n and text[i] != "\n":
                i += 1
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = n if end < 0 else end + 2
        else:
            out.append(c)
            i += 1
    return re.sub(r",(\s*[}\]])", r"\1", "".join(out))


def read_tsconfig_paths(path, content):
    """(base directory, {pattern: [targets]}) of a tsconfig.json's
    ``compilerOptions.paths``, relative to ``baseUrl`` when it is set, else
    to the file's directory; None without paths. ``extends`` is not read."""
    import json

    try:
        config = json.loads(_strip_jsonc(content.decode("utf-8", "replace")))
    except ValueError:
        return None
    options = config.get("compilerOptions") if isinstance(config, dict) else None
    paths = options.get("paths") if isinstance(options, dict) else None
    if not isinstance(paths, dict):
        return None
    directory = path.rpartition("/")[0]
    base = options.get("baseUrl")
    base = _join(directory, base) if isinstance(base, str) else directory
    if base is None:
        return None
    return base, {
        k: [t for t in v if isinstance(t, str)]
        for k, v in paths.items()
        if isinstance(v, list)
    }


def resolve_script_alias(file, source, files, configs):
    """The repository file a ``paths`` alias (``@server/models/x``) names,
    by the nearest enclosing tsconfig.json with paths: {config directory:
    (base directory, paths)}. The longest matching prefix wins, as in
    TypeScript."""
    directory = file.rpartition("/")[0]
    while True:
        if directory in configs:
            break
        if not directory:
            return None
        directory = directory.rpartition("/")[0]
    base, paths = configs[directory]
    best = None
    for pattern, targets in paths.items():
        if "*" in pattern:
            prefix, _, suffix = pattern.partition("*")
            if (
                source.startswith(prefix)
                and source.endswith(suffix)
                and len(source) >= len(prefix) + len(suffix)
            ):
                rest = source[len(prefix) : len(source) - len(suffix)]
                key = len(prefix)
            else:
                continue
        elif pattern == source:
            rest, key = "", len(pattern) + 1
        else:
            continue
        if best is None or key > best[0]:
            best = (key, rest, targets)
    if best is None:
        return None
    for target in best[2]:
        joined = _join(base, target.replace("*", best[1]))
        found = joined is not None and _script_file(joined, files)
        if found:
            return found
    return None


def read_package_entries(path, content):
    """(name, directory, entry paths, {dependency: spec}, subpaths) of a
    package.json: the entry points its ``exports["."]`` (every condition),
    ``types``, ``typings``, ``main`` and ``module`` give, and the targets of
    each other ``exports`` key ({"src/*": ["./src/*.ts"]}), or None when it
    has no exports map; None without a name."""
    import json

    try:
        manifest = json.loads(content)
    except ValueError:
        return None
    if not isinstance(manifest, dict) or not isinstance(manifest.get("name"), str):
        return None
    entries, subpaths = [], {}
    exported = manifest.get("exports")
    if isinstance(exported, dict) and any(k.startswith(".") for k in exported):
        for key, value in exported.items():
            if key.startswith("./"):
                found, stack = [], [value]
                while stack:
                    item = stack.pop()
                    if isinstance(item, str):
                        found.append(item)
                    elif isinstance(item, dict):
                        stack.extend(item.values())
                    elif isinstance(item, list):
                        stack.extend(item)
                subpaths[key[2:]] = found
        exported = exported.get(".")
    stack = [exported]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            entries.append(item)
        elif isinstance(item, dict):
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    for key in ("types", "typings", "main", "module"):
        if isinstance(manifest.get(key), str):
            entries.append(manifest[key])
    dependencies = {}
    for section in ("dependencies", "devDependencies", "peerDependencies"):
        for name, spec in (manifest.get(section) or {}).items():
            if isinstance(spec, str):
                dependencies[name] = spec
    if not isinstance(manifest.get("exports"), dict) or not any(
        k.startswith(".") for k in manifest["exports"]
    ):
        subpaths = None  # no exports map: every file of the package is open
    return manifest["name"], path.rpartition("/")[0], entries, dependencies, subpaths


def read_tsconfig_out(path, content):
    """(outDir, rootDir) of a tsconfig file's own ``compilerOptions``,
    relative to the repository; None without an outDir. Without a rootDir,
    the compiler's own default when ``include`` names one directory
    (``["src"]``, ``["src/**/*"]``): the sources' common directory."""
    import json

    try:
        config = json.loads(_strip_jsonc(content.decode("utf-8", "replace")))
    except ValueError:
        return None
    options = config.get("compilerOptions") if isinstance(config, dict) else None
    if not isinstance(options, dict):
        return None
    out, source = options.get("outDir"), options.get("rootDir")
    if isinstance(out, str) and source is None:
        include = config.get("include")
        if isinstance(include, list) and len(include) == 1:
            source = _include_directory(include[0])
    if not (isinstance(out, str) and isinstance(source, str)):
        return None
    directory = path.rpartition("/")[0]
    out, source = _join(directory, out), _join(directory, source)
    return None if out is None or source is None else (out, source)


def _include_directory(pattern):
    """The one directory a tsconfig ``include`` entry names (``src``,
    ``src/**/*``, ``./src/**/*.ts``), or None."""
    if not isinstance(pattern, str):
        return None
    parts = [p for p in pattern.split("/") if p not in ("", ".")]
    while parts and ("*" in parts[-1] or "." in parts[-1]):
        parts.pop()
    if not parts or any("*" in p or p == ".." for p in parts):
        return None
    return "/".join(parts)


def workspace_links(manifests):
    """{package directory: version} of the packages that npm and Yarn
    workspaces link: those whose directory a ``workspaces`` glob of a
    package.json above them names. ``manifests`` is [(path, content)]."""
    import json

    globs, versions = [], {}
    for path, content in manifests:
        try:
            manifest = json.loads(content)
        except ValueError:
            continue
        if not isinstance(manifest, dict):
            continue
        directory = path.rpartition("/")[0]
        if isinstance(manifest.get("version"), str):
            versions[directory] = manifest["version"]
        listed = manifest.get("workspaces")
        if isinstance(listed, dict):
            listed = listed.get("packages")
        if isinstance(listed, list):
            for glob in listed:
                if isinstance(glob, str) and not glob.startswith("!"):
                    joined = _join(directory, glob)
                    if joined:
                        globs.append(joined.split("/"))
    from fnmatch import fnmatchcase

    def named(directory):
        parts = directory.split("/")
        return any(
            len(parts) == len(glob)
            and all(fnmatchcase(p, g) for p, g in zip(parts, glob))
            for glob in globs
            if "**" not in glob
        )

    return {d: v for d, v in versions.items() if d and named(d)}


def _version(text):
    parts = text.split(".")
    if len(parts) != 3 or not all(p.isdigit() for p in parts):
        return None
    return tuple(int(p) for p in parts)


def satisfies(spec, version):
    """Whether an exact, ``^``, ``~`` or ``*`` version range takes
    ``version``; None when the range is of another form."""
    spec = spec.strip()
    if spec in ("*", "", "latest"):
        return True
    have = _version(version)
    if have is None:
        return spec == version
    kind = spec[0] if spec[:1] in "^~" else "="
    want = _version(spec.lstrip("^~="))
    if want is None:
        return None
    if have < want:
        return False
    if kind == "=":
        return have == want
    if kind == "~":
        return have[:2] == want[:2]
    # ^: the first non-zero part is fixed.
    fixed = next((i for i, part in enumerate(want) if part), 2) + 1
    return have[:fixed] == want[:fixed]


def resolve_workspace_module(file, source, files, packages, outputs, linked=None):
    """The repository file a workspace package import (``@scope/name``)
    names. The importing file's nearest package.json must depend on the
    name through the ``workspace:`` protocol, or by a range
    the member's version satisfies when ``linked`` names it, and exactly one package.json
    of the repository must carry it. An entry point that is a repository
    file is that file; one under a tsconfig's ``outDir`` in the package's
    directory is the source the compiler writes it from, under ``rootDir``
    (``dist/index.js`` from ``src/index.ts``). The entries must agree on one
    source. A subpath (``@scope/name/src/schema``) goes through the
    package's ``exports`` map when it has one, else to that path in the
    package. ``packages`` is [(name, directory, entries, dependencies,
    subpaths)];
    ``outputs`` is {tsconfig directory: [(outDir, rootDir)]}; ``linked``
    is ``workspace_links``: a dependency on a linked member by a version
    range it satisfies resolves too."""
    if source.startswith(".") or source.startswith("/"):
        return None
    parts = source.split("/")
    name = "/".join(parts[:2]) if source.startswith("@") else parts[0]
    rest = "/".join(parts[2:] if source.startswith("@") else parts[1:])
    owner = None
    for package in packages:
        directory = package[1]
        if (directory == "" or file.startswith(directory + "/")) and (
            owner is None or len(directory) > len(owner[1])
        ):
            owner = package
    if owner is None:
        return None
    spec = owner[3].get(name, "")
    members = [p for p in packages if p[0] == name]
    if len(members) != 1:
        return None
    if not spec.startswith("workspace:") and not (
        # npm and Yarn workspaces link a member whose version the range takes.
        linked and members[0][1] in linked and satisfies(spec, linked[members[0][1]])
    ):
        return None
    _, directory, entries, _, subpaths = members[0]
    if rest and subpaths is not None:
        # Node's exports map: an exact subpath, else the longest pattern.
        if rest in subpaths:
            entries = subpaths[rest]
        else:
            best = None
            for key, targets in subpaths.items():
                prefix, star, suffix = key.partition("*")
                if (
                    star
                    and rest.startswith(prefix)
                    and rest.endswith(suffix)
                    and len(rest) >= len(prefix) + len(suffix)
                    and (best is None or len(prefix) > len(best[0]))
                ):
                    middle = rest[len(prefix) : len(rest) - len(suffix)]
                    best = (prefix, [t.replace("*", middle) for t in targets])
            if best is None:
                return None
            entries = best[1]
        rest = ""
    found = set()
    for entry in [rest] if rest else entries:
        path = _join(directory, entry)
        if path is None:
            continue
        direct = _script_file(path, files)
        if direct:
            found.add(direct)
            continue
        for out, root in outputs.get(directory, ()):
            if path.startswith(out + "/"):
                stem = re.sub(r"\.d\.ts$|\.(?:m|c)?js$", "", path[len(out) + 1 :])
                written = _script_file(f"{root}/{stem}" if root else stem, files)
                if written:
                    found.add(written)
    return found.pop() if len(found) == 1 else None


# MyBatis: mapper XML and annotations -----------------------------------------

_MYBATIS = "org.apache.ibatis.annotations"
MYBATIS_STATEMENTS = ("select", "insert", "update", "delete")


@dataclass
class _XmlElement:
    tag: str
    attributes: dict
    children: list  # str or _XmlElement
    line: int


def _parse_xml(content):
    """The root element of an XML document, with line numbers, or None.
    External entities and DTDs are not loaded."""
    import xml.parsers.expat

    parser = xml.parsers.expat.ParserCreate()
    root, stack = [], []

    def start(tag, attributes):
        element = _XmlElement(tag, attributes, [], parser.CurrentLineNumber)
        (stack[-1].children if stack else root).append(element)
        stack.append(element)

    def end(tag):
        stack.pop()

    def text(data):
        if stack:
            stack[-1].children.append(data)

    def entity(*_):
        raise ValueError("entity declarations are not read")

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = text
    parser.EntityDeclHandler = entity
    try:
        parser.Parse(content, True)
    except (xml.parsers.expat.ExpatError, ValueError):
        return None
    return root[0] if root else None


_MYBATIS_PARAMETER = re.compile(r"#\{[^}]*\}")
_MYBATIS_SUBSTITUTION = re.compile(r"\$\{[^}]*\}")


def _mybatis_text(element, fragments, depth=0):
    """The SQL of a statement element with every dynamic branch kept:
    ``<if>``/``<choose>``/``<foreach>`` bodies, ``<where>`` and ``<set>``
    keywords, ``<trim>`` prefixes and suffixes, and ``<include>`` of a
    ``<sql>`` fragment; ``<selectKey>`` and ``<bind>`` are left out, and an
    include that is not found leaves unfixed text."""
    parts = []
    for child in element.children:
        if isinstance(child, str):
            parts.append(child)
            continue
        tag = child.tag
        if tag in ("selectKey", "bind"):
            continue
        if tag == "include":
            fragment = fragments.get(child.attributes.get("refid", ""))
            parts.append(
                PLACEHOLDER
                if fragment is None or depth > 10
                else _mybatis_text(fragment, fragments, depth + 1)
            )
            continue
        inner = _mybatis_text(child, fragments, depth)
        if tag == "where":
            inner = f" WHERE {inner} "
        elif tag == "set":
            inner = f" SET {inner} "
        elif tag == "trim":
            a = child.attributes
            inner = f" {a.get('prefix', '')} {inner} {a.get('suffix', '')} "
        elif tag == "foreach":
            a = child.attributes
            inner = f" {a.get('open', '')} {inner} {a.get('close', '')} "
        parts.append(f" {inner} ")
    return "".join(parts)


def mybatis_sql(text):
    """SQL with MyBatis parameters: ``#{x}`` is a bind marker, ``${x}`` text
    the code does not fix."""
    return _MYBATIS_SUBSTITUTION.sub(PLACEHOLDER, _MYBATIS_PARAMETER.sub("?", text))


def _sql_statement(text):
    if text is None or text.replace(PLACEHOLDER, "").strip() == "":
        return None
    statement = statement_tables(text)
    if not statement.names_tables() and PLACEHOLDER in text:
        return None
    return statement


@dataclass(frozen=True)
class MapperStatement:
    file: str
    namespace: str
    id: str
    statement: Statement | None
    line: int


def extract_mybatis_xml(file, content):
    """The statements of a MyBatis mapper XML file (root ``<mapper
    namespace>``), or None when the file is not one."""
    root = _parse_xml(content)
    if root is None or root.tag != "mapper" or not root.attributes.get("namespace"):
        return None
    namespace = root.attributes["namespace"]
    fragments = {}
    for child in root.children:
        if (
            isinstance(child, _XmlElement)
            and child.tag == "sql"
            and "id" in child.attributes
        ):
            fragments[child.attributes["id"]] = child
            fragments[f"{namespace}.{child.attributes['id']}"] = child
    found = []
    for child in root.children:
        if not isinstance(child, _XmlElement) or child.tag not in MYBATIS_STATEMENTS:
            continue
        if "id" not in child.attributes:
            continue
        text = mybatis_sql(_mybatis_text(child, fragments))
        found.append(
            MapperStatement(
                file,
                namespace,
                child.attributes["id"],
                _sql_statement(text),
                child.line,
            )
        )
    return found


def mybatis_script(text):
    """The SQL of an annotation value: a ``<script>`` element is read as
    mapper XML."""
    if text is not None and text.lstrip().startswith("<script>"):
        root = _parse_xml(text.encode("utf-8"))
        text = PLACEHOLDER if root is None else _mybatis_text(root, {})
    return None if text is None else mybatis_sql(text)


# Laravel Eloquent default table names ---------------------------------------

# Generated from doctrine/inflector 2.0.10 lib/Doctrine/Inflector/Rules/English
_DOCTRINE_PLURALS = (
    ("(s)tatus$", "\\1\\2tatuses"),
    ("(quiz)$", "\\1zes"),
    ("^(ox)$", "\\1\\2en"),
    ("([m|l])ouse$", "\\1ice"),
    ("(matr|vert|ind)(ix|ex)$", "\\1ices"),
    ("(x|ch|ss|sh)$", "\\1es"),
    ("([^aeiouy]|qu)y$", "\\1ies"),
    ("(hive|gulf)$", "\\1s"),
    ("(?:([^f])fe|([lr])f)$", "\\1\\2ves"),
    ("sis$", "ses"),
    ("([ti])um$", "\\1a"),
    ("(tax)on$", "\\1a"),
    ("(c)riterion$", "\\1riteria"),
    ("(p)erson$", "\\1eople"),
    ("(m)an$", "\\1en"),
    ("(c)hild$", "\\1hildren"),
    ("(f)oot$", "\\1eet"),
    ("(buffal|her|potat|tomat|volcan)o$", "\\1\\2oes"),
    ("(alumn|bacill|cact|foc|fung|nucle|radi|stimul|syllab|termin|vir)us$", "\\1i"),
    ("us$", "uses"),
    ("(alias)$", "\\1es"),
    ("(analys|ax|cris|test|thes)is$", "\\1es"),
    ("s$", "s"),
    ("^$", ""),
    ("$", "s"),
)
_DOCTRINE_UNINFLECTED_PLURAL = (
    "\\w+media",
    "advice",
    "aircraft",
    "amoyese",
    "art",
    "audio",
    "baggage",
    "bison",
    "borghese",
    "bream",
    "breeches",
    "britches",
    "buffalo",
    "butter",
    "cantus",
    "carp",
    "cattle",
    "chassis",
    "clippers",
    "clothing",
    "coal",
    "cod",
    "coitus",
    "compensation",
    "congoese",
    "contretemps",
    "coreopsis",
    "corps",
    "cotton",
    "data",
    "debris",
    "deer",
    "diabetes",
    "djinn",
    "education",
    "eland",
    "elk",
    "emoji",
    "equipment",
    "evidence",
    "faroese",
    "feedback",
    "fish",
    "flounder",
    "flour",
    "foochowese",
    "food",
    "furniture",
    "gallows",
    "genevese",
    "genoese",
    "gilbertese",
    "gold",
    "headquarters",
    "herpes",
    "hijinks",
    "homework",
    "hottentotese",
    "impatience",
    "information",
    "innings",
    "jackanapes",
    "jeans",
    "jedi",
    "kin",
    "kiplingese",
    "knowledge",
    "kongoese",
    "leather",
    "love",
    "lucchese",
    "luggage",
    "mackerel",
    "Maltese",
    "management",
    "metadata",
    "mews",
    "money",
    "moose",
    "mumps",
    "music",
    "nankingese",
    "news",
    "nexus",
    "niasese",
    "nutrition",
    "offspring",
    "oil",
    "patience",
    "pekingese",
    "piedmontese",
    "pincers",
    "pistoiese",
    "plankton",
    "pliers",
    "pokemon",
    "police",
    "polish",
    "portuguese",
    "proceedings",
    "progress",
    "rabies",
    "rain",
    "research",
    "rhinoceros",
    "rice",
    "salmon",
    "sand",
    "sarawakese",
    "scissors",
    "sea[- ]bass",
    "series",
    "shavese",
    "shears",
    "sheep",
    "siemens",
    "silk",
    "sms",
    "soap",
    "social media",
    "spam",
    "species",
    "staff",
    "sugar",
    "swine",
    "talent",
    "toothpaste",
    "traffic",
    "travel",
    "trousers",
    "trout",
    "tuna",
    "us",
    "vermontese",
    "vinegar",
    "weather",
    "wenchowese",
    "wheat",
    "whiting",
    "wildebeest",
    "wood",
    "wool",
    "yengeese",
    "people",
    "trivia",
    "\\w+ware$",
    "media",
)
_DOCTRINE_IRREGULAR = (
    ("atlas", "atlases"),
    ("axis", "axes"),
    ("axe", "axes"),
    ("beef", "beefs"),
    ("blouse", "blouses"),
    ("brother", "brothers"),
    ("cafe", "cafes"),
    ("cave", "caves"),
    ("chateau", "chateaux"),
    ("niveau", "niveaux"),
    ("child", "children"),
    ("canvas", "canvases"),
    ("cookie", "cookies"),
    ("brownie", "brownies"),
    ("corpus", "corpuses"),
    ("cow", "cows"),
    ("criterion", "criteria"),
    ("curriculum", "curricula"),
    ("demo", "demos"),
    ("domino", "dominoes"),
    ("echo", "echoes"),
    ("epoch", "epochs"),
    ("foot", "feet"),
    ("fungus", "fungi"),
    ("ganglion", "ganglions"),
    ("gas", "gases"),
    ("genie", "genies"),
    ("genus", "genera"),
    ("goose", "geese"),
    ("graffito", "graffiti"),
    ("hippopotamus", "hippopotami"),
    ("hoof", "hoofs"),
    ("human", "humans"),
    ("iris", "irises"),
    ("larva", "larvae"),
    ("leaf", "leaves"),
    ("lens", "lenses"),
    ("loaf", "loaves"),
    ("man", "men"),
    ("medium", "media"),
    ("memorandum", "memoranda"),
    ("money", "monies"),
    ("mongoose", "mongooses"),
    ("motto", "mottoes"),
    ("move", "moves"),
    ("mythos", "mythoi"),
    ("niche", "niches"),
    ("nucleus", "nuclei"),
    ("numen", "numina"),
    ("occiput", "occiputs"),
    ("octopus", "octopuses"),
    ("opus", "opuses"),
    ("ox", "oxen"),
    ("passerby", "passersby"),
    ("penis", "penises"),
    ("person", "people"),
    ("plateau", "plateaux"),
    ("runner-up", "runners-up"),
    ("safe", "safes"),
    ("sex", "sexes"),
    ("sieve", "sieves"),
    ("soliloquy", "soliloquies"),
    ("son-in-law", "sons-in-law"),
    ("syllabus", "syllabi"),
    ("testis", "testes"),
    ("thief", "thieves"),
    ("tooth", "teeth"),
    ("tornado", "tornadoes"),
    ("trilby", "trilbys"),
    ("turf", "turfs"),
    ("valve", "valves"),
    ("volcano", "volcanoes"),
    ("abuse", "abuses"),
    ("avalanche", "avalanches"),
    ("cache", "caches"),
    ("criterion", "criteria"),
    ("curve", "curves"),
    ("emphasis", "emphases"),
    ("foe", "foes"),
    ("grave", "graves"),
    ("hoax", "hoaxes"),
    ("medium", "media"),
    ("neurosis", "neuroses"),
    ("save", "saves"),
    ("wave", "waves"),
    ("oasis", "oases"),
    ("valve", "valves"),
    ("zombie", "zombies"),
)


def _php_replacement(template, groups):
    """A preg_replace template for re.sub: ``\\N`` of a group the pattern
    does not have is empty, as in PHP."""
    return re.sub(
        r"\\(\d+)",
        lambda m: f"\\g<{m.group(1)}>" if int(m.group(1)) <= groups else "",
        template.replace("\\\\", "\x01"),
    ).replace("\x01", "\\\\")


_DOCTRINE_PLURAL_RULES = tuple(
    (rule, _php_replacement(template, rule.groups))
    for pattern, template in _DOCTRINE_PLURALS
    for rule in [re.compile(pattern, re.IGNORECASE | re.ASCII)]
)
_DOCTRINE_UNINFLECTED = re.compile(
    "^(?:" + "|".join(_DOCTRINE_UNINFLECTED_PLURAL) + ")$", re.IGNORECASE | re.ASCII
)
# Substitutions keys by the lower-case word; a later pair replaces an
# earlier one, as PHP array assignment does.
_DOCTRINE_IRREGULAR_PLURAL = {}
for _singular, _plural_word in _DOCTRINE_IRREGULAR:
    _DOCTRINE_IRREGULAR_PLURAL[_singular] = _plural_word


def doctrine_pluralize(word):
    """doctrine/inflector 2.0's English ``Inflector::pluralize``: words
    left uninflected, then irregular words (keeping an upper-case first
    letter), then the first matching transformation."""
    if word == "":
        return ""
    if _DOCTRINE_UNINFLECTED.search(word):
        return word
    lower = word.lower()
    if lower in _DOCTRINE_IRREGULAR_PLURAL:
        to = _DOCTRINE_IRREGULAR_PLURAL[lower]
        return to[0].upper() + to[1:] if lower[0] != word[0] else to
    for rule, replacement in _DOCTRINE_PLURAL_RULES:
        if rule.search(word):
            return rule.sub(replacement, word)
    return word


_LARAVEL_UNCOUNTABLE = ("recommended", "related")


def _php_ucwords(text):
    return re.sub(
        r"(^|[ \t\r\n\f\v])([a-z])", lambda m: m.group(1) + m.group(2).upper(), text
    )


def laravel_plural(value):
    """Laravel's ``Pluralizer::plural`` (count 2): Doctrine's plural with
    the case of the original word."""
    if value.lower() in _LARAVEL_UNCOUNTABLE or not re.search(
        r"[A-Za-z0-9\u0080-\uffff]$", value
    ):
        return value
    plural = doctrine_pluralize(value)
    for function in (
        str.lower,
        str.upper,
        lambda t: t[:1].upper() + t[1:],
        _php_ucwords,
    ):
        if function(value) == value:
            return function(plural)
    return plural


def laravel_table_name(class_name):
    """Eloquent's default ``getTable()``: ``Str::snake(Str::pluralStudly(
    class_basename))`` (``UserProfile`` is ``user_profiles``,
    ``HTTPLog`` is ``h_t_t_p_logs``)."""
    value = class_name.rpartition("\\")[2]
    parts = re.split(r"(.)(?=[A-Z])", value)
    plural = "".join(parts[:-1]) + laravel_plural(parts[-1])
    if re.fullmatch(r"[a-z]+", plural):
        return plural
    plural = re.sub(r"\s+", "", _php_ucwords(plural))
    return re.sub(r"(.)(?=[A-Z])", r"\1_", plural).lower()


ELOQUENT_BASES = {
    "Illuminate\\Database\\Eloquent\\Model",
    "Illuminate\\Foundation\\Auth\\User",
}
ELOQUENT_PIVOTS = {
    "Illuminate\\Database\\Eloquent\\Relations\\Pivot",
    "Illuminate\\Database\\Eloquent\\Relations\\MorphPivot",
}
LARAVEL_SCHEMA = {"Illuminate\\Support\\Facades\\Schema", "Schema"}
LARAVEL_DB = {"Illuminate\\Support\\Facades\\DB", "DB"}
# Query builder methods: reading, and writing (anywhere in a chain).
ELOQUENT_READS = {
    "all", "find", "findOrFail", "findMany", "findOr", "first", "firstOrFail",
    "firstWhere", "sole", "where", "whereIn", "whereNotIn", "whereKey",
    "whereNull", "whereNotNull", "whereHas", "whereBetween", "orWhere", "query",
    "get", "count", "exists", "doesntExist", "pluck", "value", "paginate",
    "simplePaginate", "cursorPaginate", "cursor", "chunk", "chunkById", "each",
    "lazy", "latest", "oldest", "orderBy", "orderByDesc", "with", "withCount",
    "has", "select", "sum", "max", "min", "avg", "distinct", "groupBy", "limit",
    "take", "skip", "firstOrNew", "join", "leftJoin",
}  # fmt: skip
ELOQUENT_WRITES = {
    "create", "forceCreate", "insert", "insertGetId", "insertOrIgnore",
    "upsert", "update", "updateOrInsert", "delete", "forceDelete", "destroy",
    "truncate", "increment", "decrement", "incrementEach", "decrementEach",
    "firstOrCreate", "updateOrCreate", "createMany", "restore",
}  # fmt: skip
ELOQUENT_READ_WRITES = {"firstOrCreate", "updateOrCreate", "updateOrInsert"}


@dataclass(frozen=True)
class PhpClass:
    file: str
    class_id: str | None
    path: str  # fully qualified, without a leading backslash
    superclass: str | None  # fully qualified
    table: str | None  # protected $table = literal; PLACEHOLDER if not literal
    abstract: bool
    line: int
    column: int


@dataclass(frozen=True)
class PhpAccess:
    file: str
    caller_id: str | None
    model: str | None  # fully qualified class, or None for DB::table
    table: str | None  # DB::table's literal table
    reads: bool
    writes: bool
    line: int
    column: int


def _php_literal(node, content):
    if node is None:
        return None
    if node.type in ("string", "encapsed_string"):
        parts = []
        for child in node.named_children:
            if child.type == "string_content":
                parts.append(_text(child, content))
            else:
                return None
        return "".join(parts)
    return None


def _php_arguments(node):
    arguments = node.child_by_field_name("arguments")
    return [
        a.named_children[0] if a.type == "argument" and a.named_children else a
        for a in (arguments.named_children if arguments is not None else ())
        if a.type != "comment"
    ]


def extract_php_eloquent(tree, content, file, definitions):
    """(classes, accesses, tables) of one PHP file: classes with their
    resolved superclass and ``$table``, static Eloquent calls
    (``Model::where(...)``) and ``DB::table('t')`` chains, and the tables
    ``Schema::create`` (or ``Schema::rename``'s target) makes."""
    classes, accesses, tables, sql_uses = [], [], [], []
    namespace, uses = "", {}

    def resolve(written):
        if written is None:
            return None
        if written.startswith("\\"):
            return written[1:]
        head, _, rest = written.partition("\\")
        if head in uses:
            return uses[head] + ("\\" + rest if rest else "")
        if written in ("self", "static", "parent"):
            return None
        return f"{namespace}\\{written}" if namespace else written

    def use_clauses(declaration):
        prefix = ""
        for child in declaration.named_children:
            if child.type == "namespace_name":
                prefix = _text(child, content) + "\\"
            elif child.type == "namespace_use_clause":
                add_clause(child, "")
            elif child.type == "namespace_use_group":
                for clause in child.named_children:
                    if clause.type == "namespace_use_clause":
                        add_clause(clause, prefix)

    def add_clause(clause, prefix):
        if any(c.type in ("function", "const") for c in clause.children):
            return
        alias = clause.child_by_field_name("alias")
        target = next(
            (c for c in clause.named_children if c.type in ("qualified_name", "name")),
            None,
        )
        if target is None:
            return
        path = (prefix + _text(target, content)).lstrip("\\")
        uses[
            _text(alias, content) if alias is not None else path.rpartition("\\")[2]
        ] = path

    def chain_methods(call):
        names, node = [], call
        while node.parent is not None and node.parent.type == "member_call_expression":
            if node.parent.child_by_field_name("object") != node:
                break
            node = node.parent
            names.append(_text(node.child_by_field_name("name"), content))
        return names

    def access(call, model, table, method):
        chain = [method, *chain_methods(call)]
        writes = any(m in ELOQUENT_WRITES for m in chain)
        reads = any(m in ELOQUENT_READS | ELOQUENT_READ_WRITES for m in chain) or (
            not writes
        )
        accesses.append(
            PhpAccess(
                file,
                _innermost(definitions, file, call),
                model,
                table,
                reads,
                writes,
                call.start_point.row + 1,
                call.start_point.column,
            )
        )

    def walk(node):
        nonlocal namespace
        for child in node.named_children:
            if child.type == "namespace_definition":
                name = child.child_by_field_name("name")
                namespace = _text(name, content) if name is not None else ""
                uses.clear()
                body = child.child_by_field_name("body")
                if body is not None:
                    walk(body)
                continue
            if child.type == "namespace_use_declaration":
                use_clauses(child)
                continue
            if child.type == "class_declaration":
                name = child.child_by_field_name("name")
                base = next(
                    (c for c in child.named_children if c.type == "base_clause"), None
                )
                written = (
                    _text(base.named_children[0], content)
                    if base is not None and base.named_children
                    else None
                )
                table = None
                body = child.child_by_field_name("body")
                for member in body.named_children if body is not None else ():
                    if member.type != "property_declaration":
                        continue
                    if any(c.type == "static_modifier" for c in member.named_children):
                        continue
                    for element in member.named_children:
                        if element.type != "property_element":
                            continue
                        variable = element.child_by_field_name("name")
                        if variable is None or _text(variable, content) != "$table":
                            continue
                        values = [c for c in element.named_children if c != variable]
                        table = (
                            (_php_literal(values[-1], content) or PLACEHOLDER)
                            if values
                            else None
                        )
                path = (
                    f"{namespace}\\{_text(name, content)}"
                    if namespace
                    else _text(name, content)
                )
                classes.append(
                    PhpClass(
                        file,
                        _innermost(definitions, file, name),
                        path,
                        resolve(written),
                        table,
                        any(
                            c.type == "abstract_modifier" for c in child.named_children
                        ),
                        name.start_point.row + 1,
                        name.start_point.column,
                    )
                )
            sql = _php_sql_argument(child, content, resolve)
            if sql is not None:
                text = _php_sql_text(sql, content)
                words = (
                    re.findall(r"[A-Za-z_]+", _COMMENT_OR_STRING.sub(_blank, text))
                    if text is not None
                    else ()
                )
                if words and words[0].lower() in SQL_VERBS:
                    statement = statement_tables(text)
                    if not statement.names_tables() and PLACEHOLDER in text:
                        statement = None
                    sql_uses.append(
                        SqlUse(
                            file,
                            _innermost(definitions, file, child),
                            "php-sql",
                            False,
                            statement,
                            child.start_point.row + 1,
                            child.start_point.column,
                        )
                    )
            if child.type == "scoped_call_expression":
                scope = resolve(_text(child.child_by_field_name("scope"), content))
                method = _text(child.child_by_field_name("name"), content)
                arguments = _php_arguments(child)
                first = _php_literal(arguments[0], content) if arguments else None
                if scope in LARAVEL_SCHEMA and method == "create" and first:
                    tables.append((table_key(first), child.start_point.row + 1))
                elif (
                    scope in LARAVEL_SCHEMA
                    and method == "rename"
                    and len(arguments) > 1
                ):
                    target = _php_literal(arguments[1], content)
                    if target:
                        tables.append((table_key(target), child.start_point.row + 1))
                elif scope in LARAVEL_DB and method == "table" and arguments:
                    # DB::table('schema.users as u'): the table is users.
                    name = re.split(r"\s+as\s+", first or "", flags=re.I)[0].strip()
                    access(
                        child,
                        None,
                        table_key(name.rpartition(".")[2]) if name else PLACEHOLDER,
                        method,
                    )
                elif scope is not None and method in ELOQUENT_READS | ELOQUENT_WRITES:
                    access(child, scope, None, method)
            walk(child)

    walk(tree.root_node)
    return classes, accesses, tables, sql_uses


# PHP: SQL text passed to PDO, mysqli, pg_*, Doctrine DBAL and DB:: ---------

LARAVEL_SQL_METHODS = {
    "select", "selectOne", "selectResultSets", "scalar", "cursor", "insert",
    "update", "delete", "statement", "affectingStatement", "unprepared",
}  # fmt: skip
PHP_SQL_METHODS = {
    # PDO and mysqli
    "query", "prepare", "exec", "real_query", "multi_query",
    # Doctrine DBAL
    "executeQuery", "executeStatement", "executeUpdate", "executeCacheQuery",
    "fetchAllAssociative", "fetchAssociative", "fetchAllNumeric",
    "fetchNumeric", "fetchOne", "fetchFirstColumn", "fetchAllKeyValue",
    "fetchAllAssociativeIndexed", "iterateAssociative", "iterateNumeric",
    "iterateColumn", "iterateKeyValue",
}  # fmt: skip
# Functions taking SQL: {name: (argument index with 2 arguments or fewer, else)}.
PHP_SQL_FUNCTIONS = {
    "mysqli_query": (1, 1),
    "mysqli_real_query": (1, 1),
    "mysqli_multi_query": (1, 1),
    "mysqli_prepare": (1, 1),
    "mysqli_execute_query": (1, 1),
    "pg_query": (-1, 1),
    "pg_send_query": (1, 1),
    "pg_query_params": (0, 1),
    "pg_send_query_params": (1, 1),
    "pg_prepare": (-1, 2),
    "pg_send_prepare": (2, 2),
}
_PHP_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "v": "\v", "f": "\f", "0": " "}
_PHP_BLOCKS = ("compound_statement", "program")
_PHP_FUNCTIONS = (
    "function_definition",
    "method_declaration",
    "anonymous_function",
    "arrow_function",
)


def _php_sql_argument(node, content, resolve):
    """The argument node that holds SQL in a PHP call, or None."""
    if node.type in ("member_call_expression", "nullsafe_member_call_expression"):
        method = _text(node.child_by_field_name("name"), content)
        target = node.child_by_field_name("object")
        on_connection = (
            target is not None
            and target.type == "scoped_call_expression"
            and resolve(_text(target.child_by_field_name("scope"), content))
            in LARAVEL_DB
            and _text(target.child_by_field_name("name"), content) == "connection"
        )
        if method not in PHP_SQL_METHODS and not (
            on_connection and method in LARAVEL_SQL_METHODS
        ):
            return None
        index = 0
    elif node.type == "scoped_call_expression":
        scope = resolve(_text(node.child_by_field_name("scope"), content))
        if scope not in LARAVEL_DB or (
            _text(node.child_by_field_name("name"), content) not in LARAVEL_SQL_METHODS
        ):
            return None
        index = 0
    elif node.type == "function_call_expression":
        name = _text(node.child_by_field_name("function"), content).lstrip("\\")
        if name.lower() not in PHP_SQL_FUNCTIONS:
            return None
        arguments = _php_arguments(node)
        short, long = PHP_SQL_FUNCTIONS[name.lower()]
        index = short if len(arguments) <= 2 else long
        if not arguments or index >= len(arguments) or -index > len(arguments):
            return None
        return arguments[index]
    else:
        return None
    arguments = _php_arguments(node)
    return arguments[index] if len(arguments) > index else None


def _php_assignments(variable, content):
    """The texts ``variable`` may hold where it is used, from ``$x = ...``
    and ``$x .= ...`` assignments before it in the same function: a list of
    alternatives, each a list of the right sides joined in order; None when
    it is assigned some other way."""
    name = _text(variable, content)
    scope = next((a for a in _ancestors(variable) if a.type in _PHP_FUNCTIONS), None)
    if scope is None:
        scope = variable
        while scope.parent is not None:
            scope = scope.parent
    found = []
    stack = [scope]
    while stack:
        node = stack.pop()
        if node is not scope and node.type in _PHP_FUNCTIONS:
            continue
        stack.extend(reversed(node.named_children))
        if node.type not in (
            "assignment_expression",
            "augmented_assignment_expression",
        ):
            continue
        if node.end_byte > variable.start_byte:
            continue
        left = node.child_by_field_name("left")
        if left is None or _text(left, content) != name:
            continue
        operator = node.child_by_field_name("operator")
        written = (
            "="
            if node.type == "assignment_expression"
            else (_text(operator, content) if operator is not None else "")
        )
        found.append(
            (node.start_byte, written, node.child_by_field_name("right"), node)
        )
    found.sort(key=lambda f: f[0])
    if any(f[1] not in ("=", ".=") for f in found):
        return None
    # The last assignment in a block enclosing the use always runs before
    # it and replaces what came earlier; later assignments inside nested
    # branches may run instead, so each is an alternative text.
    around = {a.id for a in _ancestors(variable)}

    def dominates(assignment):
        block = next((a for a in _ancestors(assignment) if a.type in _PHP_BLOCKS), None)
        return block is not None and block.id in around

    def branches(statement):
        body = statement.child_by_field_name("body")
        clauses = [c for c in statement.named_children if c.type.startswith("else")]
        if body is None or not any(c.type == "else_clause" for c in clauses):
            return None  # Without an else no branch need run.
        return [body, *clauses]

    starts = [i for i, f in enumerate(found) if f[1] == "="]
    kill = max((found[i][0] for i in starts if dominates(found[i][3])), default=-1)
    # An if/else whose every branch assigns, in a block enclosing the use,
    # replaces what came before it too.
    for i in starts:
        for statement in _ancestors(found[i][3]):
            if statement.type != "if_statement" or not dominates(statement):
                continue
            parts = branches(statement)
            if parts and all(
                any(
                    found[j][1] == "="
                    and part.start_byte <= found[j][0] < part.end_byte
                    for j in starts
                )
                for part in parts
            ):
                kill = max(kill, statement.start_byte)
    starts = [i for i in starts if found[i][0] >= kill]
    if not starts:
        return None
    # Each start, with the appends that follow it (all of them, as any
    # branch may run them), is one text the statement may run.
    return [
        [found[i][2]] + [f[2] for f in found[i + 1 :] if f[1] == ".="] for i in starts
    ]


def _php_sql_text(node, content, depth=0, classes=None):
    """The text of a PHP string expression: literals, heredocs and nowdocs,
    ``.`` joins, ``sprintf`` templates and local variables built from them;
    what the code does not fix becomes PLACEHOLDER. None when the
    expression is not text. ``classes(written)``, when given, resolves the
    class an ``X::class`` part names, for DQL."""
    if node is None or depth > 4:
        return None
    if node.type == "class_constant_access_expression" and classes is not None:
        parts = node.named_children
        if len(parts) == 2 and _text(parts[1], content) == "class":
            return classes(_text(parts[0], content))
        return None
    if node.type in ("string", "encapsed_string", "heredoc", "nowdoc"):
        parts = []
        body = node
        for child in node.named_children:
            if child.type in ("heredoc_body", "nowdoc_body"):
                body = child
        for child in body.named_children:
            if child.type in ("string_content", "nowdoc_string"):
                parts.append(_text(child, content))
            elif child.type == "escape_sequence":
                escaped = _text(child, content)[1:]
                parts.append(_PHP_ESCAPES.get(escaped, escaped[:1]))
            elif child.type in ("heredoc_start", "heredoc_end"):
                continue
            else:
                parts.append(PLACEHOLDER)
        return "".join(parts)
    if node.type == "parenthesized_expression" and node.named_children:
        return _php_sql_text(node.named_children[0], content, depth, classes)
    if node.type == "binary_expression":
        operator = node.child_by_field_name("operator")
        if operator is None or _text(operator, content) != ".":
            return None
        sides = [
            _php_sql_text(node.child_by_field_name(side), content, depth, classes)
            for side in ("left", "right")
        ]
        return "".join(PLACEHOLDER if p is None else p for p in sides)
    if node.type == "function_call_expression":
        name = _text(node.child_by_field_name("function"), content).lstrip("\\")
        arguments = _php_arguments(node)
        if name.lower() == "sprintf" and arguments:
            template = _php_sql_text(arguments[0], content, depth, classes)
            if template is not None:
                return re.sub(
                    r"%(?:\d+\$)?[-+ 0]*(?:'.)?\d*(?:\.\d+)?[bcdeEfFgGosuxX]",
                    PLACEHOLDER,
                    template.replace("%%", "\x01"),
                ).replace("\x01", "%")
        return None
    if node.type == "variable_name":
        texts = []
        for values in _php_assignments(node, content) or ():
            parts = [_php_sql_text(v, content, depth + 1, classes) for v in values]
            if parts[0] is None:
                return None
            texts.append("".join(PLACEHOLDER if p is None else p for p in parts))
        # Alternatives as one text: the tables of any branch.
        return " ;\n".join(texts) if texts else None
    return None


def resolve_eloquent(classes):
    """({class path: (table, how)}, unresolved paths) of the concrete
    Eloquent models: classes whose superclass chain, through classes of the
    repository, reaches Eloquent's Model or Authenticatable (or a pivot).
    The table is the nearest ``$table`` up the chain ("explicit"), else the
    default name of the class itself ("default"); a pivot without
    ``$table`` (Laravel singularizes its name) and a ``$table`` that is not
    a literal are unresolved."""
    by_path = {}
    for c in classes:
        by_path.setdefault(c.path, []).append(c)
    single = {p: cs[0] for p, cs in by_path.items() if len(cs) == 1}

    def chain(path, seen=()):
        c = single.get(path)
        if c is None or path in seen or c.superclass is None:
            return None
        if c.superclass in ELOQUENT_BASES | ELOQUENT_PIVOTS:
            return [c], c.superclass in ELOQUENT_PIVOTS
        found = chain(c.superclass, (*seen, path))
        return None if found is None else ([c, *found[0]], found[1])

    tables, unresolved = {}, []
    for path, c in sorted(single.items()):
        found = chain(path)
        if found is None or c.abstract:
            continue
        ancestors, pivot = found
        written = next((a.table for a in ancestors if a.table is not None), None)
        if written == PLACEHOLDER or (written is None and pivot):
            unresolved.append(path)
        elif written is not None:
            tables[path] = (table_key(written.rpartition(".")[2]), "explicit")
        else:
            tables[path] = (laravel_table_name(path), "default")
    return tables, unresolved


# Sequelize: models, migrations and static model calls -------------------------

# The English plural rules of the npm ``inflection`` package 1.13.4, which
# Sequelize 6 uses for default table names (``Utils.pluralize``), copied
# from its ``lib/inflection.js``: the first rule whose pattern matches wins;
# a rule without a replacement leaves an already plural word as it is.
_INFLECTION_UNCOUNTABLE = frozenset(
    (
        "accommodation",
        "adulthood",
        "advertising",
        "advice",
        "aggression",
        "aid",
        "air",
        "aircraft",
        "alcohol",
        "anger",
        "applause",
        "arithmetic",
        "assistance",
        "athletics",
        "bacon",
        "baggage",
        "beef",
        "biology",
        "blood",
        "botany",
        "bread",
        "butter",
        "carbon",
        "cardboard",
        "cash",
        "chalk",
        "chaos",
        "chess",
        "crossroads",
        "countryside",
        "dancing",
        "deer",
        "dignity",
        "dirt",
        "dust",
        "economics",
        "education",
        "electricity",
        "engineering",
        "enjoyment",
        "envy",
        "equipment",
        "ethics",
        "evidence",
        "evolution",
        "fame",
        "fiction",
        "flour",
        "flu",
        "food",
        "fuel",
        "fun",
        "furniture",
        "gallows",
        "garbage",
        "garlic",
        "genetics",
        "gold",
        "golf",
        "gossip",
        "gratitude",
        "grief",
        "guilt",
        "gymnastics",
        "happiness",
        "hardware",
        "harm",
        "hate",
        "hatred",
        "health",
        "heat",
        "help",
        "homework",
        "honesty",
        "honey",
        "hospitality",
        "housework",
        "humour",
        "hunger",
        "hydrogen",
        "ice",
        "importance",
        "inflation",
        "information",
        "innocence",
        "iron",
        "irony",
        "jam",
        "jewelry",
        "judo",
        "karate",
        "knowledge",
        "lack",
        "laughter",
        "lava",
        "leather",
        "leisure",
        "lightning",
        "linguine",
        "linguini",
        "linguistics",
        "literature",
        "litter",
        "livestock",
        "logic",
        "loneliness",
        "luck",
        "luggage",
        "macaroni",
        "machinery",
        "magic",
        "management",
        "mankind",
        "marble",
        "mathematics",
        "mayonnaise",
        "measles",
        "methane",
        "milk",
        "minus",
        "money",
        "mud",
        "music",
        "mumps",
        "nature",
        "news",
        "nitrogen",
        "nonsense",
        "nurture",
        "nutrition",
        "obedience",
        "obesity",
        "oxygen",
        "pasta",
        "patience",
        "physics",
        "poetry",
        "pollution",
        "poverty",
        "pride",
        "psychology",
        "publicity",
        "punctuation",
        "quartz",
        "racism",
        "relaxation",
        "reliability",
        "research",
        "respect",
        "revenge",
        "rice",
        "rubbish",
        "rum",
        "safety",
        "scenery",
        "seafood",
        "seaside",
        "series",
        "shame",
        "sheep",
        "shopping",
        "sleep",
        "smoke",
        "smoking",
        "snow",
        "soap",
        "software",
        "soil",
        "spaghetti",
        "species",
        "steam",
        "stuff",
        "stupidity",
        "sunshine",
        "symmetry",
        "tennis",
        "thirst",
        "thunder",
        "timber",
        "traffic",
        "transportation",
        "trust",
        "underwear",
        "unemployment",
        "unity",
        "validity",
        "veal",
        "vegetation",
        "vegetarianism",
        "vengeance",
        "violence",
        "vitality",
        "warmth",
        "wealth",
        "weather",
        "welfare",
        "wheat",
        "wildlife",
        "wisdom",
        "yoga",
        "zinc",
        "zoology",
    )
)
_INFLECTION_PLURALS = (
    ("^(m|wom)en$", None),
    ("(pe)ople$", None),
    ("(child)ren$", None),
    ("([ti])a$", None),
    ("((a)naly|(b)a|(d)iagno|(p)arenthe|(p)rogno|(s)ynop|(t)he)ses$", None),
    ("(database)s$", None),
    ("(drive)s$", None),
    ("(hi|ti)ves$", None),
    ("(curve)s$", None),
    ("([lr])ves$", None),
    ("([^fo])ves$", None),
    ("([^aeiouy]|qu)ies$", None),
    ("(s)eries$", None),
    ("(m)ovies$", None),
    ("(x|ch|ss|sh)es$", None),
    ("([m|l])ice$", None),
    ("(bus)es$", None),
    ("(o)es$", None),
    ("(shoe)s$", None),
    ("(cris|ax|test)es$", None),
    ("(octop|vir)uses$", None),
    ("(alias|canvas|status|campus)es$", None),
    ("^(summons|bonus)es$", None),
    ("^(ox)en", None),
    ("(matr)ices$", None),
    ("^feet$", None),
    ("^teeth$", None),
    ("^geese$", None),
    ("(quiz)zes$", None),
    ("^(whereas)es$", None),
    ("^(criteri)a$", None),
    ("^genera$", None),
    ("^(m|wom)an$", "$1en"),
    ("(pe)rson$", "$1ople"),
    ("(child)$", "$1ren"),
    ("(drive)$", "$1s"),
    ("^(ox)$", "$1en"),
    ("(ax|test)is$", "$1es"),
    ("(octop|vir)us$", "$1uses"),
    ("(alias|status|canvas|campus)$", "$1es"),
    ("^(summons|bonus)$", "$1es"),
    ("(bu)s$", "$1ses"),
    ("(buffal|tomat|potat)o$", "$1oes"),
    ("([ti])um$", "$1a"),
    ("sis$", "ses"),
    ("(?:([^f])fe|([lr])f)$", "$1$2ves"),
    ("(hi|ti)ve$", "$1ves"),
    ("([^aeiouy]|qu)y$", "$1ies"),
    ("(matr)ix$", "$1ices"),
    ("(vert|ind)ex$", "$1ices"),
    ("(x|ch|ss|sh)$", "$1es"),
    ("([m|l])ouse$", "$1ice"),
    ("^foot$", "feet"),
    ("^tooth$", "teeth"),
    ("^goose$", "geese"),
    ("(quiz)$", "$1zes"),
    ("^(whereas)$", "$1es"),
    ("^(criteri)on$", "$1a"),
    ("^genus$", "genera"),
    ("s$", "s"),
    ("$", "s"),
)


def _js_replacement(template):
    return re.sub(r"\$(\d)", r"\\g<\1>", template)


_INFLECTION_PLURAL_RULES = tuple(
    (re.compile(pattern, re.I), None if r is None else _js_replacement(r))
    for pattern, r in _INFLECTION_PLURALS
)


def inflection_pluralize(word):
    """``inflection.pluralize(word)`` of the npm package 1.13.4."""
    if word.lower() in _INFLECTION_UNCOUNTABLE:
        return word
    for pattern, replacement in _INFLECTION_PLURAL_RULES:
        if pattern.search(word):
            if replacement is not None:
                word = pattern.sub(replacement, word)
            break
    return word


def inflection_underscore(word):
    """``inflection.underscore(word)`` of the npm package 1.13.4."""
    return "/".join(
        re.sub(r"^_", "", re.sub(r"([A-Z])", r"_\1", part)) for part in word.split("::")
    ).lower()


def sequelize_table_name(model_name, freeze=False, underscored=False):
    """Sequelize 6's default table name of a model (``Model.init``): the
    model name itself with ``freezeTableName``, else its plural, underscored
    with ``underscored``."""
    if freeze:
        return model_name
    plural = inflection_pluralize(model_name)
    return inflection_underscore(plural) if underscored else plural


SEQUELIZE_PACKAGES = {"sequelize", "@sequelize/core", "sequelize-typescript"}
SEQUELIZE_READS = {
    "findAll", "findOne", "findByPk", "findAndCountAll", "count", "max", "min",
    "sum", "aggregate", "findOrBuild",
}  # fmt: skip
SEQUELIZE_WRITES = {
    "create", "bulkCreate", "update", "destroy", "upsert", "truncate",
    "restore", "increment", "decrement",
}  # fmt: skip
SEQUELIZE_READ_WRITES = {"findOrCreate", "findCreateFind"}
SEQUELIZE_OPTIONS = ("tableName", "modelName", "freezeTableName", "underscored")
UNKNOWN = object()  # An option whose value the code does not fix.


@dataclass(frozen=True)
class SequelizeModel:
    """A class (``class X extends Model``) or a ``define`` call. ``options``
    holds the literal SEQUELIZE_OPTIONS values (UNKNOWN when not fixed), or
    is None when the options are not an object literal. ``superclass`` is
    "base" for Sequelize's own Model, else the name of a class."""

    file: str
    kind: str  # "class" or "define"
    name: str  # class name, or the name given to define
    binding: str | None  # the variable a define is assigned to
    model_id: str | None
    superclass: str | None
    decorated: bool
    options: tuple | None
    line: int
    column: int
    superclass_module: str | None = None  # the module it is imported from


@dataclass(frozen=True)
class SequelizeUse:
    file: str
    caller_id: str | None
    model: str
    reads: bool
    writes: bool
    line: int
    column: int
    # (path of model names, model name) of each model the call's include
    # option loads, nested includes under the model that includes them.
    includes: tuple = ()


def script_bindings(root, content):
    """{local name: (module, imported name)} bound by ``import`` (named,
    default as "default", namespace as "*") or ``require`` (the whole module
    as "default", a destructured or ``.member`` name as itself)."""
    found = {}
    for node in root.named_children:
        if node.type != "import_statement":
            continue
        source = _script_string(node.child_by_field_name("source"), content)
        if source is None:
            continue
        for clause in node.named_children:
            if clause.type != "import_clause":
                continue
            for part in clause.named_children:
                if part.type == "identifier":
                    found[_text(part, content)] = (source, "default")
                elif part.type == "namespace_import":
                    for c in part.named_children:
                        if c.type == "identifier":
                            found[_text(c, content)] = (source, "*")
                elif part.type == "named_imports":
                    for spec in part.named_children:
                        if spec.type != "import_specifier":
                            continue
                        name = _text(spec.child_by_field_name("name"), content)
                        alias = spec.child_by_field_name("alias")
                        local = _text(alias, content) if alias is not None else name
                        found[local] = (source, name)

    def required(node):
        member = None
        if node is not None and node.type == "member_expression":
            member = _text(node.child_by_field_name("property"), content)
            node = node.child_by_field_name("object")
        if node is None or node.type != "call_expression":
            return None
        callee, receiver, args = _call_parts(node, content)
        if callee != "require" or receiver is not None or len(args) != 1:
            return None
        source = _script_string(args[0], content)
        return None if source is None else (source, member)

    for declarator in _descendants(root, "variable_declarator"):
        found_require = required(declarator.child_by_field_name("value"))
        name = declarator.child_by_field_name("name")
        if found_require is None or name is None:
            continue
        source, member = found_require
        if name.type == "identifier":
            found[_text(name, content)] = (source, member or "default")
        elif name.type == "object_pattern" and member is None:
            for part in name.named_children:
                if part.type == "shorthand_property_identifier_pattern":
                    text = _text(part, content)
                    found[text] = (source, text)
                elif part.type == "pair_pattern":
                    key = part.child_by_field_name("key")
                    value = part.child_by_field_name("value")
                    if value is not None and value.type == "identifier":
                        found[_text(value, content)] = (source, _text(key, content))
    return found


def _script_key(node, content):
    if node is None:
        return None
    if node.type in ("property_identifier", "identifier"):
        return _text(node, content)
    return _script_string(node, content)


def _sequelize_options(node, content):
    """The SEQUELIZE_OPTIONS of an options object literal as sorted pairs,
    or None when ``node`` is not an object literal or spreads another."""
    if node is None or node.type != "object":
        return None
    found = {}
    for pair in node.named_children:
        if pair.type == "spread_element":
            return None
        if pair.type == "shorthand_property_identifier":
            if _text(pair, content) in SEQUELIZE_OPTIONS:
                found[_text(pair, content)] = UNKNOWN
            continue
        if pair.type != "pair":
            continue
        key = _script_key(pair.child_by_field_name("key"), content)
        if key not in SEQUELIZE_OPTIONS:
            continue
        value = pair.child_by_field_name("value")
        if value is not None and value.type in ("true", "false"):
            found[key] = value.type == "true"
        else:
            text = _script_string(value, content)
            found[key] = UNKNOWN if text is None else text
    return tuple(sorted(found.items()))


def sequelize_define_options(root, content):
    """The ``define`` option objects of a file that constructs ``new
    Sequelize``: a list of option tuples (None for a non-literal object)."""
    if not any(
        _text(n.child_by_field_name("constructor"), content) == "Sequelize"
        for n in _descendants(root, "new_expression")
    ):
        return []
    found = []
    for pair in _descendants(root, "pair"):
        if _script_key(pair.child_by_field_name("key"), content) == "define":
            found.append(_sequelize_options(pair.child_by_field_name("value"), content))
    return found


def _heritage(node):
    """The expression a class extends, or None."""
    for child in node.named_children:
        if child.type != "class_heritage":
            continue
        for part in child.named_children:
            if part.type == "extends_clause":
                return part.child_by_field_name("value") or (
                    part.named_children[0] if part.named_children else None
                )
            return part
    return None


def extract_sequelize(tree, content, file, definitions):
    """(models, inits, tables, uses) of one TypeScript or JavaScript file:
    classes extending a Model (decorated with sequelize-typescript's
    ``@Table`` or not), ``X.init(attributes, options)`` calls, ``define``
    calls, ``queryInterface.createTable``/``renameTable`` tables and static
    model calls (``User.findAll``, ``db.User.create``)."""
    root = tree.root_node
    bindings = script_bindings(root, content)
    sequelize = {
        local: name
        for local, (source, name) in bindings.items()
        if source in SEQUELIZE_PACKAGES
    }
    models, inits, tables, uses = [], {}, [], []
    local_models = set()
    classes = [
        *_descendants(root, "class_declaration"),
        *_descendants(root, "abstract_class_declaration"),
    ]
    for node in classes:
        name_node = node.child_by_field_name("name")
        base = _heritage(node)
        if name_node is None or base is None:
            continue
        superclass = module = None
        if base.type == "identifier":
            written = _text(base, content)
            if sequelize.get(written) == "Model":
                superclass = "base"
            elif written in bindings:
                module, imported = bindings[written]
                superclass = written if imported in ("default", "*") else imported
            else:
                superclass = written
        elif base.type == "member_expression":
            target = base.child_by_field_name("object")
            if (
                target is not None
                and sequelize.get(_text(target, content)) in ("default", "*")
                and _text(base.child_by_field_name("property"), content) == "Model"
            ):
                superclass = "base"
        if superclass is None:
            continue
        decorators = [c for c in node.named_children if c.type == "decorator"]
        if node.parent is not None and node.parent.type == "export_statement":
            decorators += [
                c for c in node.parent.named_children if c.type == "decorator"
            ]
        decorated, options = False, ()
        for decorator in decorators:
            call = decorator.named_children[0] if decorator.named_children else None
            if call is not None and call.type == "identifier":
                callee, args = _text(call, content), []
            elif call is not None and call.type == "call_expression":
                callee, receiver, args = _call_parts(call, content)
                if receiver is not None:
                    continue
            else:
                continue
            if sequelize.get(callee) != "Table":
                continue
            decorated = True
            options = _sequelize_options(args[0], content) if args else ()
        name = _text(name_node, content)
        local_models.add(name)
        models.append(
            SequelizeModel(
                file,
                "class",
                name,
                None,
                _innermost(definitions, file, name_node),
                superclass,
                decorated,
                options,
                name_node.start_point.row + 1,
                name_node.start_point.column,
                module,
            )
        )
    calls = list(_descendants(root, "call_expression"))
    for call in calls:
        method, receiver, args = _call_parts(call, content)
        if receiver is None:
            continue
        where = _call_function(call).child_by_field_name("property")
        line, column = where.start_point.row + 1, where.start_point.column
        if method == "init" and receiver.type == "identifier" and len(args) >= 2:
            inits.setdefault(_text(receiver, content), []).append(
                _sequelize_options(args[1], content)
            )
        elif method == "define" and args:
            written = _text(receiver, content).rpartition(".")[2]
            if not sequelize and "sequelize" not in written.lower():
                continue
            name = _script_string(args[0], content)
            if name is None:
                continue
            binding = None
            parent = call.parent
            while parent is not None and parent.type in (
                "await_expression",
                "parenthesized_expression",
            ):
                parent = parent.parent
            if parent is not None and parent.type == "variable_declarator":
                target = parent.child_by_field_name("name")
                if target is not None and target.type == "identifier":
                    binding = _text(target, content)
            options = _sequelize_options(args[2], content) if len(args) > 2 else ()
            local_models.update(n for n in (name, binding) if n)
            models.append(
                SequelizeModel(
                    file,
                    "define",
                    name,
                    binding,
                    _innermost(definitions, file, call),
                    None,
                    False,
                    options,
                    line,
                    column,
                )
            )
        elif method in ("createTable", "renameTable") and args:
            interface = (
                receiver.type == "identifier"
                and _text(receiver, content) == "queryInterface"
            ) or (
                receiver.type == "call_expression"
                and _call_parts(receiver, content)[0] == "getQueryInterface"
            )
            if not interface:
                continue
            argument = args[-1] if method == "renameTable" else args[0]
            name = _script_string(argument, content)
            if argument.type == "object":
                options = dict(_sequelize_options(argument, content) or ())
                name = options.get("tableName")
            if isinstance(name, str) and name:
                tables.append((name, line))
    def model_named(receiver):
        """The model a written name stands for: a model of this file, an
        imported one, or a property of an imported object or of a models
        registry; None otherwise."""
        if receiver.type == "identifier":
            written = _text(receiver, content)
            if written in local_models:
                return written
            if written in bindings:
                imported = bindings[written][1]
                return written if imported in ("default", "*") else imported
        elif receiver.type == "member_expression":
            target = receiver.child_by_field_name("object")
            if target is not None and (
                (target.type == "identifier" and _text(target, content) in bindings)
                or (
                    target.type == "member_expression"
                    and _text(target.child_by_field_name("property"), content)
                    == "models"
                )
            ):
                return _text(receiver.child_by_field_name("property"), content)
        return None

    def includes(node, path=()):
        """(path, model) of each model an include option names: a model,
        ``{ model, include }``, or an array of them."""
        found = []
        if node is None:
            return found
        items = node.named_children if node.type == "array" else [node]
        for item in items:
            nested = None
            if item.type == "object":
                options = {}
                for pair in item.named_children:
                    key = (
                        pair.child_by_field_name("key") if pair.type == "pair" else None
                    )
                    if key is not None:
                        options[_text(key, content).strip("\"'")] = (
                            pair.child_by_field_name("value")
                        )
                item, nested = options.get("model"), options.get("include")
                if item is None:
                    continue
            name = model_named(item)
            if name is None:
                continue
            found.append(((*path, name), name))
            found.extend(includes(nested, (*path, name)))
        return found

    for call in calls:
        method, receiver, args = _call_parts(call, content)
        if receiver is None:
            continue
        if method not in SEQUELIZE_READS | SEQUELIZE_WRITES | SEQUELIZE_READ_WRITES:
            continue
        model = model_named(receiver)
        if model is None:
            continue
        loaded = []
        # The options object: the first argument, after the key for
        # findByPk.
        options = next((a for a in reversed(args) if a.type == "object"), None)
        if method in SEQUELIZE_READS and options is not None:
            for pair in options.named_children:
                key = pair.child_by_field_name("key") if pair.type == "pair" else None
                if key is not None and _text(key, content).strip("\"'") == "include":
                    loaded = includes(pair.child_by_field_name("value"))
        where = _call_function(call).child_by_field_name("property")
        uses.append(
            SequelizeUse(
                file,
                _innermost(definitions, file, call),
                model,
                method in SEQUELIZE_READS | SEQUELIZE_READ_WRITES,
                method in SEQUELIZE_WRITES | SEQUELIZE_READ_WRITES,
                where.start_point.row + 1,
                where.start_point.column,
                tuple(loaded),
            )
        )
    return models, inits, tables, uses


def merge_sequelize_defines(found):
    """The repository's global (freezeTableName, underscored): False when
    unset, UNKNOWN when not fixed or set differently in several places."""
    values = {"freezeTableName": set(), "underscored": set()}
    for options in found:
        if options is None:
            return UNKNOWN, UNKNOWN
        given = dict(options)
        for key in values:
            values[key].add(given.get(key, False))
    merged = []
    for key in ("freezeTableName", "underscored"):
        seen = values[key] or {False}
        merged.append(
            next(iter(seen)) if len(seen) == 1 and UNKNOWN not in seen else UNKNOWN
        )
    return tuple(merged)


def resolve_sequelize(models, inits, defines, scope=None, resolve=None):
    """{index into ``models``: (table, "explicit" | "default", names)} and
    the unresolved indices. A class is a model when its superclass chain
    reaches Sequelize's Model through classes of the repository (the one
    class of a name in its namespace, else in the repository) and it is
    decorated with ``@Table`` or has an ``init`` call in its file; its
    options come from the decorator or that call, over the global ``define``
    options. A superclass imported from a module that ``resolve(file,
    module)`` finds in the repository is looked up in that file first."""
    scope = scope or (lambda file: "")
    by_name = {}
    for index, m in enumerate(models):
        if m.kind == "class":
            by_name.setdefault(m.name, []).append(index)

    def lookup(name, file, module):
        if module is not None and resolve is not None:
            path = resolve(file, module)
            if path is not None:
                there = [
                    i
                    for i, m in enumerate(models)
                    if m.kind == "class" and m.file == path
                ]
                named = [i for i in there if models[i].name == name]
                if len(named) == 1 or len(there) == 1:
                    return (named or there)[0]
        candidates = by_name.get(name, [])
        own = [i for i in candidates if scope(models[i].file) == scope(file)]
        found = own or candidates
        return found[0] if len(found) == 1 else None

    def reaches_base(index, seen=()):
        m = models[index]
        if m.superclass == "base":
            return True
        if index in seen or m.superclass is None:
            return False
        parent = lookup(m.superclass, m.file, m.superclass_module)
        return parent is not None and reaches_base(parent, (*seen, index))

    freeze_all, underscored_all = defines
    tables, unresolved = {}, []
    for index, m in enumerate(models):
        options = m.options
        if m.kind == "class":
            if not reaches_base(index):
                continue
            calls = inits.get((m.file, m.name), [])
            if not m.decorated and not calls:
                continue
            if calls:
                options = calls[0] if len(calls) == 1 else None
        if options is None:
            unresolved.append(index)
            continue
        given = dict(options)
        if any(v is UNKNOWN for v in given.values()):
            unresolved.append(index)
            continue
        model_name = given.get("modelName", m.name)
        names = {model_name, m.binding if m.kind == "define" else m.name} - {None}
        if given.get("tableName"):
            tables[index] = (table_key(given["tableName"]), "explicit", names)
            continue
        freeze = given.get("freezeTableName", freeze_all)
        underscored = given.get("underscored", underscored_all)
        if freeze is UNKNOWN or underscored is UNKNOWN:
            unresolved.append(index)
            continue
        tables[index] = (
            table_key(sequelize_table_name(model_name, freeze, underscored)),
            "default",
            names,
        )
    return tables, unresolved


# Mongoose: rules and uncountables of mongoose 8.9.5's lib/helpers/pluralize.js
# (the same as mongoose-legacy-pluralize, which mongoose 5 used). Each rule
# carries the first mongoose major that has it: 6 added "goose", 7 "human".
_MONGOOSE_PLURALS = (
    (r"human$", "humans", 7),
    (r"(m)an$", "$1en", 5),
    (r"(pe)rson$", "$1ople", 5),
    (r"(child)$", "$1ren", 5),
    (r"^(ox)$", "$1en", 5),
    (r"(ax|test)is$", "$1es", 5),
    (r"(octop|vir)us$", "$1i", 5),
    (r"(alias|status)$", "$1es", 5),
    (r"(bu)s$", "$1ses", 5),
    (r"(buffal|tomat|potat)o$", "$1oes", 5),
    (r"([ti])um$", "$1a", 5),
    (r"sis$", "ses", 5),
    (r"(?:([^f])fe|([lr])f)$", "$1$2ves", 5),
    (r"(hive)$", "$1s", 5),
    (r"([^aeiouy]|qu)y$", "$1ies", 5),
    (r"(x|ch|ss|sh)$", "$1es", 5),
    (r"(matr|vert|ind)ix|ex$", "$1ices", 5),
    (r"([m|l])ouse$", "$1ice", 5),
    (r"(kn|w|l)ife$", "$1ives", 5),
    (r"(quiz)$", "$1zes", 5),
    (r"^goose$", "geese", 6),
    (r"s$", "s", 5),
    (r"([^a-z])$", "$1", 5),
    (r"$", "s", 5),
)
_MONGOOSE_PLURAL_RULES = tuple(
    (re.compile(pattern), _js_replacement(r), since)
    for pattern, r, since in _MONGOOSE_PLURALS
)
_MONGOOSE_UNCOUNTABLE = frozenset(
    (
        "advice energy excretion digestion cooperation health justice labour "
        "machinery equipment information pollution sewage paper money species "
        "series rain rice fish sheep moose deer news expertise status media"
    ).split()
)
MONGOOSE_MAJORS = (5, 6, 7)  # the majors whose pluralize rules differ


def mongoose_pluralize(name, major=7):
    """The collection name mongoose ``major`` (5, 6, 7 or later) gives a
    model name: ``utils.toCollectionName`` with the default pluralize."""
    if name in ("system.profile", "system.indexes"):
        return name
    word = name.lower()
    if word in _MONGOOSE_UNCOUNTABLE:
        return word
    for pattern, replacement, since in _MONGOOSE_PLURAL_RULES:
        if since <= major and pattern.search(word):
            return pattern.sub(replacement, word)
    return word


MONGOOSE_READS = {
    "find", "findOne", "findById", "countDocuments", "estimatedDocumentCount",
    "count", "distinct", "exists", "aggregate", "where",
}  # fmt: skip
MONGOOSE_WRITES = {
    "create", "insertMany", "updateOne", "updateMany", "update", "deleteOne",
    "deleteMany", "remove", "replaceOne", "bulkWrite", "bulkSave",
}  # fmt: skip
MONGOOSE_READ_WRITES = {
    "findOneAndUpdate", "findByIdAndUpdate", "findOneAndDelete",
    "findByIdAndDelete", "findOneAndRemove", "findByIdAndRemove",
    "findOneAndReplace",
}  # fmt: skip


@dataclass(frozen=True)
class MongooseModel:
    """A ``model(name, schema, collection)`` call, or a discriminator
    (``Base.discriminator(name, schema)``), which shares its base's
    collection. ``collection`` is the literal third argument (UNKNOWN when
    not fixed); ``schema`` is ("local", binding), ("import", module, name),
    ("inline", collection option) or UNKNOWN. ``base`` is a discriminator's
    base reference, the way a call receiver is given in MongooseUse."""

    file: str
    name: str
    model_id: str | None
    collection: object
    schema: object
    base: tuple | None
    line: int
    column: int


@dataclass(frozen=True)
class MongooseUse:
    """A static model call. ``target`` is ("model", index of the file's
    model), ("import", module, exported name) or ("name", model name); or
    ("field", class name, field) for ``this.field.find()`` in a class of
    the file, or ("typed", class reference, method) for a method called on
    a value whose declared type is a class, whose reads and writes come
    from that method's body."""

    file: str
    caller_id: str | None
    target: tuple
    reads: bool
    writes: bool
    line: int
    column: int


@dataclass(frozen=True)
class MongooseClass:
    """A class that may hold a model in a field, the way repository base
    classes do (``constructor(protected model: Model<T>)``, ``super(User)``).
    ``base`` is the ``extends`` class as ("local", name) or ("import",
    module, name); ``fields`` maps a field to the constructor parameter it
    is set from; ``super_args`` gives each ``super(...)`` argument as
    ("model", receiver reference), ("param", index) or None; ``effects``
    maps a method to the (field, reads, writes) of its model calls on
    ``this.field`` and ``calls`` to the methods it calls on ``this``."""

    name: str
    base: tuple | None
    fields: dict
    super_args: tuple
    methods: frozenset
    effects: dict
    calls: dict


@dataclass(frozen=True)
class MongooseFile:
    models: tuple
    uses: tuple
    # {name: collection option} of the file's schemas (None: no option).
    schemas: dict
    # {exported name: ("model", index) | ("schema", name) | ("import",
    # module, name)}; "default" is module.exports or export default.
    exports: dict
    pluralize: object  # None, "off" (pluralize(null)) or UNKNOWN
    # {name: MongooseClass} of the file's classes that extend another or
    # set a field from a constructor parameter.
    classes: dict | None = None
    # Modules re-exported whole (``export * from './x'``).
    stars: tuple = ()


def _unwrap(node):
    while node is not None and node.type in (
        "await_expression",
        "parenthesized_expression",
        "as_expression",
        "satisfies_expression",
        "non_null_expression",
    ):
        node = node.named_children[0] if node.named_children else None
    return node


def extract_mongoose(tree, content, file, definitions):
    """The MongooseFile of one TypeScript or JavaScript file, or None when
    it neither imports mongoose nor exports anything a model call could
    reach."""
    root = tree.root_node
    bindings = script_bindings(root, content)
    mongoose = {
        local: name
        for local, (source, name) in bindings.items()
        if source == "mongoose"
    }
    connections = set()  # bindings of mongoose.createConnection() / useDb()
    # A parameter typed as the mongoose module is mongoose itself:
    # ``typeof import('mongoose')``, ``typeof mongoose`` or ``Mongoose``.
    # Bindings are per file, so a name some other parameter or variable
    # of the file also declares is left out.
    typed, other = set(), set()
    for parameter in [
        *_descendants(root, "required_parameter"),
        *_descendants(root, "optional_parameter"),
    ]:
        name = parameter.child_by_field_name("pattern")
        if name is None or name.type != "identifier":
            continue
        annotation = parameter.child_by_field_name("type")
        kind = annotation.named_children[0] if annotation is not None else None
        text = _text(kind, content).replace(" ", "") if kind is not None else ""
        if (
            text in ('typeofimport("mongoose")', "typeofimport('mongoose')")
            or (
                text.startswith("typeof")
                and mongoose.get(text[len("typeof") :]) in ("default", "*")
            )
            or (
                kind is not None
                and kind.type == "type_identifier"
                and mongoose.get(text) == "Mongoose"
            )
        ):
            typed.add(_text(name, content))
        else:
            other.add(_text(name, content))
    for declarator in _descendants(root, "variable_declarator"):
        target = declarator.child_by_field_name("name")
        if target is not None and target.type == "identifier":
            other.add(_text(target, content))
    for name in typed - other:
        mongoose.setdefault(name, "default")
    if mongoose:
        namespaces = {k for k, v in mongoose.items() if v in ("default", "*")}
        for declarator in _descendants(root, "variable_declarator"):
            value = _unwrap(declarator.child_by_field_name("value"))
            target = declarator.child_by_field_name("name")
            if value is None or target is None:
                continue
            # const { Schema, model } = mongoose; const Schema = mongoose.Schema
            if value.type == "identifier" and _text(value, content) in namespaces:
                if target.type == "object_pattern":
                    for part in target.named_children:
                        if part.type == "shorthand_property_identifier_pattern":
                            mongoose[_text(part, content)] = _text(part, content)
                        elif part.type == "pair_pattern":
                            local = part.child_by_field_name("value")
                            if local is not None and local.type == "identifier":
                                mongoose[_text(local, content)] = _script_key(
                                    part.child_by_field_name("key"), content
                                )
                continue
            if (
                value.type == "member_expression"
                and target.type == "identifier"
                and _text(value.child_by_field_name("object"), content) in namespaces
            ):
                mongoose[_text(target, content)] = _text(
                    value.child_by_field_name("property"), content
                )
                continue
            if value.type != "call_expression":
                continue
            method, receiver, _ = _call_parts(value, content)
            if method in ("createConnection", "useDb") and target.type == "identifier":
                connections.add(_text(target, content))

    def mongoose_root(node):
        """Whether ``node`` is mongoose itself, a connection, or a member
        of one (``mongoose.connection``)."""
        while node is not None and node.type == "member_expression":
            node = node.child_by_field_name("object")
        if node is None or node.type != "identifier":
            return False
        text = _text(node, content)
        return mongoose.get(text) in ("default", "*") or text in connections

    def is_schema(node):
        """``new Schema(...)``, or ``Schema(...)``, which Mongoose's Schema
        constructor turns into the same ``new`` call."""
        node = _unwrap(node)
        if node is None or node.type not in ("new_expression", "call_expression"):
            return False
        constructor = node.child_by_field_name(
            "constructor" if node.type == "new_expression" else "function"
        )
        if constructor is None:
            return False
        if constructor.type == "identifier":
            return mongoose.get(_text(constructor, content)) == "Schema"
        return (
            constructor.type == "member_expression"
            and _text(constructor.child_by_field_name("property"), content) == "Schema"
            and mongoose_root(constructor.child_by_field_name("object"))
        )

    constants = {}
    for declarator in _descendants(root, "variable_declarator"):
        target = declarator.child_by_field_name("name")
        if target is not None and target.type == "identifier":
            constants.setdefault(_text(target, content), []).append(
                declarator.child_by_field_name("value")
            )

    def collection_in(node, depth=0):
        """The ``collection`` key an options expression sets: None when
        unset, UNKNOWN when the code does not fix it. Object literals,
        spreads, constants of the file and ``Object.assign``, lodash
        ``defaults``/``assign``/``merge``/``extend``/``clone`` are read."""
        node = _unwrap(node)
        if node is None or depth > 8:
            return UNKNOWN
        if node.type == "object":
            found = set()
            for pair in node.named_children:
                if pair.type == "spread_element":
                    inner = pair.named_children[0] if pair.named_children else None
                    found.add(collection_in(inner, depth + 1))
                elif pair.type == "shorthand_property_identifier":
                    if _text(pair, content) == "collection":
                        return UNKNOWN
                elif pair.type == "pair":
                    key = pair.child_by_field_name("key")
                    if key is not None and key.type == "computed_property_name":
                        return UNKNOWN
                    if _script_key(key, content) == "collection":
                        text = _script_string(
                            pair.child_by_field_name("value"), content
                        )
                        found.add(text or UNKNOWN)
            found.discard(None)
            return found.pop() if len(found) == 1 else (UNKNOWN if found else None)
        if node.type == "identifier":
            text = _text(node, content)
            values = constants.get(text, [])
            if not values and text in bindings and bindings[text][0] != "mongoose":
                # Options imported from another file, resolved across files.
                return ("option", *bindings[text])
            if len(values) != 1:
                return UNKNOWN
            return collection_in(values[0], depth + 1)
        if node.type == "call_expression":
            method, receiver, args = _call_parts(node, content)
            merging = method in (
                "defaults",
                "assign",
                "merge",
                "extend",
                "defaultsDeep",
            )
            cloning = method in ("clone", "cloneDeep")
            if receiver is not None and _text(receiver, content) not in (
                "_",
                "Object",
                "lodash",
            ):
                return UNKNOWN
            if not (merging or cloning) or (cloning and len(args) != 1):
                return UNKNOWN
            found = {collection_in(a, depth + 1) for a in args}
            found.discard(None)
            return found.pop() if len(found) == 1 else (UNKNOWN if found else None)
        return UNKNOWN

    def collection_option(node):
        """The ``collection`` option of a ``new Schema(fields, options)``."""
        arguments = node.child_by_field_name("arguments")
        args = [
            a
            for a in (arguments.named_children if arguments else ())
            if a.type != "comment"
        ]
        return collection_in(args[1]) if len(args) >= 2 else None

    def model_name(node):
        """The model a receiver names directly: ``mongoose.model('User')``,
        ``this.model('User')``, ``mongoose.models.User``."""
        node = _unwrap(node)
        if node is None:
            return None
        if node.type == "call_expression":
            method, receiver, args = _call_parts(node, content)
            if method == "model" and len(args) == 1 and receiver is not None:
                if receiver.type == "this" or mongoose_root(receiver):
                    return _script_string(args[0], content)
            return None
        if node.type == "member_expression":
            target = node.child_by_field_name("object")
            if (
                target is not None
                and target.type == "member_expression"
                and _text(target.child_by_field_name("property"), content) == "models"
                and mongoose_root(target.child_by_field_name("object"))
            ):
                return _text(node.child_by_field_name("property"), content)
        return None

    schemas, schema_nodes = {}, {}
    for declarator in _descendants(root, "variable_declarator"):
        target = declarator.child_by_field_name("name")
        value = declarator.child_by_field_name("value")
        if target is not None and target.type == "identifier" and is_schema(value):
            name = _text(target, content)
            schema_nodes[name] = _unwrap(value)
            schemas[name] = collection_option(_unwrap(value))
    # @nestjs/mongoose: @Schema(options) classes, SchemaFactory.createForClass.
    nest = {
        local: name
        for local, (source, name) in bindings.items()
        if source == "@nestjs/mongoose"
    }
    decorated = {}
    if nest:
        for node in _descendants(root, "class_declaration"):
            name_node = node.child_by_field_name("name")
            decorators = [c for c in node.named_children if c.type == "decorator"]
            if node.parent is not None and node.parent.type == "export_statement":
                decorators += [
                    c for c in node.parent.named_children if c.type == "decorator"
                ]
            for decorator in decorators:
                call = decorator.named_children[0] if decorator.named_children else None
                if call is None or name_node is None:
                    continue
                if (
                    call.type == "identifier"
                    and nest.get(_text(call, content)) == "Schema"
                ):
                    decorated[_text(name_node, content)] = None
                elif call.type == "call_expression":
                    callee, receiver, args = _call_parts(call, content)
                    if receiver is None and nest.get(callee) == "Schema":
                        decorated[_text(name_node, content)] = (
                            collection_in(args[0]) if args else None
                        )
        for declarator in _descendants(root, "variable_declarator"):
            target = declarator.child_by_field_name("name")
            value = _unwrap(declarator.child_by_field_name("value"))
            if target is None or target.type != "identifier" or value is None:
                continue
            if value.type != "call_expression":
                continue
            method, receiver, args = _call_parts(value, content)
            if (
                method == "createForClass"
                and receiver is not None
                and nest.get(_text(receiver, content)) == "SchemaFactory"
                and len(args) == 1
            ):
                written = _text(args[0], content)
                schemas[_text(target, content)] = decorated.get(written, UNKNOWN)

    def nest_name(node):
        """A Nest model name: a string, or ``X.name`` of a class."""
        node = _unwrap(node)
        text = _script_string(node, content)
        if text:
            return text
        if (
            node is not None
            and node.type == "member_expression"
            and _text(node.child_by_field_name("property"), content) == "name"
        ):
            target = node.child_by_field_name("object")
            if target is not None and target.type == "identifier":
                written = _text(target, content)
                imported = bindings.get(written, (None, "default"))[1]
                return written if imported in ("default", "*") else imported
        return None

    models, local_models, model_nodes = [], {}, {}
    pluralize = None

    def schema_ref(node):
        node = _unwrap(node)
        if node is None:
            return UNKNOWN
        if is_schema(node):
            return ("inline", collection_option(node))
        if node.type == "identifier":
            text = _text(node, content)
            if text in schemas:
                return ("local", text)
            if text in bindings:
                return ("import", *bindings[text])
        return UNKNOWN

    def as_model(node):
        """The index of the model a ``model(...)`` or ``discriminator``
        call defines, recording it once."""
        node = _unwrap(node)
        if node is None:
            return None
        if node.type == "binary_expression":  # mongoose.models.X || model(...)
            for part in (
                node.child_by_field_name("right"),
                node.child_by_field_name("left"),
            ):
                found = as_model(part)
                if found is not None:
                    return found
            return None
        if node.type != "call_expression":
            return None
        if node.id in model_nodes:
            return model_nodes[node.id]
        method, receiver, args = _call_parts(node, content)
        base = None
        if method == "model" and len(args) >= 2:
            if receiver is None:
                if (
                    mongoose.get(_text(node.child_by_field_name("function"), content))
                    != "model"
                ):
                    return None
            elif not mongoose_root(receiver):
                return None
        elif method == "discriminator" and len(args) >= 2 and receiver is not None:
            base = receiver_ref(receiver)
            if base is None:
                return None
        else:
            return None
        name = _script_string(args[0], content)
        if not name:
            return None
        collection = None
        if method == "model" and len(args) >= 3:
            collection = _script_string(args[2], content)
            if collection is None and args[2].type == "identifier":
                # A constant of the file: ``const COLLECTION = 'x'``.
                values = constants.get(_text(args[2], content), [])
                declaration = values[0].parent.parent if values[0] else None
                if (
                    len(values) == 1
                    and declaration is not None
                    and declaration.type == "lexical_declaration"
                    and _text(declaration, content).startswith("const")
                ):
                    collection = _script_string(values[0], content)
            collection = collection or UNKNOWN
        where = node.child_by_field_name("function")
        where = where.child_by_field_name("property") or where
        models.append(
            MongooseModel(
                file,
                name,
                _innermost(definitions, file, node),
                collection,
                schema_ref(args[1]),
                base,
                where.start_point.row + 1,
                where.start_point.column,
            )
        )
        model_nodes[node.id] = len(models) - 1
        return len(models) - 1

    def receiver_ref(node):
        node = _unwrap(node)
        if node is None:
            return None
        direct = model_name(node)
        if direct:
            return ("name", direct)
        if node.type == "identifier":
            text = _text(node, content)
            if text in local_models:
                return ("model", local_models[text])
            if text in bindings and bindings[text][0] != "mongoose":
                return ("import", *bindings[text])
        elif (
            node.type == "member_expression"
            and _text(node.child_by_field_name("object"), content) == "this"
            and injected
        ):
            owner = node
            while owner is not None and owner.type not in (
                "class_declaration",
                "class",
            ):
                owner = owner.parent
            prop = _text(node.child_by_field_name("property"), content)
            name = injected.get(owner.id if owner is not None else None, {}).get(prop)
            return ("name", name) if name else None
        elif node.type == "member_expression":
            # A member of a namespace import or a required module object.
            target = node.child_by_field_name("object")
            if target is not None and target.type == "identifier":
                source, name = bindings.get(_text(target, content), (None, None))
                if source not in (None, "mongoose") and name in ("default", "*"):
                    prop = _text(node.child_by_field_name("property"), content)
                    return ("import", source, prop)
        return None

    if mongoose:
        for declarator in _descendants(root, "variable_declarator"):
            target = declarator.child_by_field_name("name")
            if target is None or target.type != "identifier":
                continue
            found = as_model(declarator.child_by_field_name("value"))
            if found is not None:
                local_models[_text(target, content)] = found
        # Discriminators of discriminators need their base bound first.
        for declarator in _descendants(root, "variable_declarator"):
            target = declarator.child_by_field_name("name")
            if target is None or target.type != "identifier":
                continue
            found = as_model(declarator.child_by_field_name("value"))
            if found is not None:
                local_models.setdefault(_text(target, content), found)
        # Any other declaration: a model returned by a factory function,
        # as LibreChat's ``createUserModel(mongoose)``, or made for effect.
        for call in _descendants(root, "call_expression"):
            as_model(call)
    injected = {}  # {class node id: {property: model name}}
    if nest:
        for call in _descendants(root, "call_expression"):
            method, receiver, args = _call_parts(call, content)
            if (
                method in ("forFeature", "forFeatureAsync")
                and receiver is not None
                and nest.get(_text(receiver, content)) == "MongooseModule"
                and args
                and args[0].type == "array"
            ):
                for entry in args[0].named_children:
                    if entry.type != "object":
                        continue
                    fields = {}
                    for pair in entry.named_children:
                        if pair.type == "pair":
                            key = _script_key(pair.child_by_field_name("key"), content)
                            fields[key] = pair.child_by_field_name("value")
                    name = nest_name(fields.get("name"))
                    if not name or "schema" not in fields:
                        continue
                    collection = None
                    if "collection" in fields:
                        collection = (
                            _script_string(fields["collection"], content) or UNKNOWN
                        )
                    models.append(
                        MongooseModel(
                            file,
                            name,
                            _innermost(definitions, file, entry),
                            collection,
                            schema_ref(fields["schema"]),
                            None,
                            entry.start_point.row + 1,
                            entry.start_point.column,
                        )
                    )
        for decorator in _descendants(root, "decorator"):
            call = decorator.named_children[0] if decorator.named_children else None
            if call is None or call.type != "call_expression":
                continue
            callee, receiver, args = _call_parts(call, content)
            if receiver is not None or nest.get(callee) != "InjectModel" or not args:
                continue
            name = nest_name(args[0])
            holder = decorator.parent
            prop = None
            if holder is not None and holder.type in (
                "required_parameter",
                "optional_parameter",
            ):
                pattern = holder.child_by_field_name("pattern")
                prop = _text(pattern, content) if pattern is not None else None
            elif holder is not None and holder.type == "public_field_definition":
                prop = _text(holder.child_by_field_name("name"), content)
            owner = holder
            while owner is not None and owner.type not in (
                "class_declaration",
                "class",
            ):
                owner = owner.parent
            if name and prop and owner is not None:
                injected.setdefault(owner.id, {})[prop] = name

    exports = {}

    def export_value(name, node):
        node = _unwrap(node)
        if node is None:
            return
        found = as_model(node) if mongoose else None
        if found is not None:
            exports[name] = ("model", found)
        elif node.type in ("identifier", "shorthand_property_identifier"):
            text = _text(node, content)
            if text in local_models:
                exports[name] = ("model", local_models[text])
            elif text in schemas:
                exports[name] = ("schema", text)
            elif text in constants:
                exports[name] = ("options", collection_in(node))
            elif text in bindings:
                exports[name] = ("import", *bindings[text])
        elif is_schema(node):
            exports[name] = ("schema-inline", collection_option(node))
        elif node.type == "object":
            exports[name] = ("options", collection_in(node))
        elif node.type == "call_expression":
            method, receiver, args = _call_parts(node, content)
            if method == "require" and receiver is None and len(args) == 1:
                source = _script_string(args[0], content)
                if source:
                    exports[name] = ("import", source, "default")
        elif node.type == "member_expression":
            target = node.child_by_field_name("object")
            if target is not None and target.type == "call_expression":
                method, receiver, args = _call_parts(target, content)
                source = _script_string(args[0], content) if len(args) == 1 else None
                if method == "require" and receiver is None and source:
                    exports[name] = (
                        "import",
                        source,
                        _text(node.child_by_field_name("property"), content),
                    )

    for node in root.named_children:
        if node.type == "export_statement":
            value = node.child_by_field_name("value")
            source = _script_string(node.child_by_field_name("source"), content)
            if value is not None:
                export_value("default", value)
                continue
            for child in node.named_children:
                if child.type in ("lexical_declaration", "variable_declaration"):
                    for declarator in child.named_children:
                        target = declarator.child_by_field_name("name")
                        if (
                            declarator.type == "variable_declarator"
                            and target is not None
                            and target.type == "identifier"
                        ):
                            export_value(
                                _text(target, content),
                                declarator.child_by_field_name("value"),
                            )
                            if _text(target, content) in schemas:
                                exports.setdefault(
                                    _text(target, content),
                                    ("schema", _text(target, content)),
                                )
                elif child.type == "export_clause":
                    for spec in child.named_children:
                        if spec.type != "export_specifier":
                            continue
                        local = _text(spec.child_by_field_name("name"), content)
                        alias = spec.child_by_field_name("alias")
                        exported = _text(alias, content) if alias is not None else local
                        if source is not None:
                            exports[exported] = ("import", source, local)
                        elif local in local_models:
                            exports[exported] = ("model", local_models[local])
                        elif local in schemas:
                            exports[exported] = ("schema", local)
                        elif local in bindings:
                            exports[exported] = ("import", *bindings[local])
        elif node.type == "expression_statement":
            expression = node.named_children[0] if node.named_children else None
            if expression is None or expression.type != "assignment_expression":
                continue
            left = expression.child_by_field_name("left")
            right = expression.child_by_field_name("right")
            written = _text(left, content) if left is not None else ""
            if written == "module.exports":
                right = _unwrap(right)
                if right is not None and right.type == "object":
                    for pair in right.named_children:
                        if pair.type == "shorthand_property_identifier":
                            export_value(_text(pair, content), pair)
                        elif pair.type == "pair":
                            key = _script_key(pair.child_by_field_name("key"), content)
                            if key:
                                export_value(key, pair.child_by_field_name("value"))
                else:
                    export_value("default", right)
            elif left is not None and left.type == "member_expression":
                target = _text(left.child_by_field_name("object"), content)
                if target in ("module.exports", "exports"):
                    export_value(
                        _text(left.child_by_field_name("property"), content), right
                    )

    # Functions whose ``this`` is a schema's model: statics assigned to
    # ``schema.statics``, given to ``schema.static()``, and the static
    # methods of a class given to ``schema.loadClass()``.
    statics = {}
    classes = {
        _text(n.child_by_field_name("name"), content): n
        for n in _descendants(root, "class_declaration")
        if n.child_by_field_name("name") is not None
    }

    def static_functions(node, schema):
        node = _unwrap(node)
        if node is None:
            return
        if node.type in ("function_expression", "function", "generator_function"):
            statics[node.id] = schema
        elif node.type == "object":
            for part in node.named_children:
                if part.type == "method_definition":
                    statics[part.id] = schema
                elif part.type == "pair":
                    static_functions(part.child_by_field_name("value"), schema)

    for node in _descendants(root, "assignment_expression"):
        left = node.child_by_field_name("left")
        if left is None or left.type != "member_expression":
            continue
        target = left.child_by_field_name("object")
        prop = _text(left.child_by_field_name("property"), content)
        if (
            target is not None
            and target.type == "member_expression"
            and _text(target.child_by_field_name("property"), content) == "statics"
            and _text(target.child_by_field_name("object"), content) in schemas
        ):
            static_functions(
                node.child_by_field_name("right"),
                _text(target.child_by_field_name("object"), content),
            )
        elif prop == "statics" and _text(target, content) in schemas:
            static_functions(node.child_by_field_name("right"), _text(target, content))
    for call in _descendants(root, "call_expression"):
        method, receiver, args = _call_parts(call, content)
        if receiver is None or receiver.type != "identifier":
            continue
        schema = _text(receiver, content)
        if schema not in schemas or not args:
            continue
        if method == "static":
            static_functions(args[-1], schema)
        elif method == "loadClass" and args[0].type == "identifier":
            body = classes.get(_text(args[0], content))
            body = None if body is None else body.child_by_field_name("body")
            for member in body.named_children if body is not None else ():
                if member.type == "method_definition" and any(
                    c.type == "static" for c in member.children
                ):
                    statics[member.id] = schema
    schema_models = {}
    for index, model in enumerate(models):
        if model.schema is not UNKNOWN and model.schema[0] == "local":
            schema_models.setdefault(model.schema[1], set()).add(index)

    def this_model(node):
        """The model ``this`` is at ``node``, inside a static."""
        while node is not None:
            if node.type in (
                "function_expression",
                "function",
                "generator_function",
                "function_declaration",
                "generator_function_declaration",
                "method_definition",
            ):
                schema = statics.get(node.id)
                found = schema_models.get(schema, set())
                return ("model", next(iter(found))) if len(found) == 1 else None
            if node.type in ("class_body", "program"):
                return None
            node = node.parent
        return None

    # Classes that may hold a model in a field, and the declared class
    # types of their properties.
    class_nodes = {}
    for node in [
        *_descendants(root, "class_declaration"),
        *_descendants(root, "abstract_class_declaration"),
    ]:
        name = node.child_by_field_name("name")
        if name is not None:
            class_nodes.setdefault(_text(name, content), node)

    def type_ref(annotation):
        """The class a type annotation names, as a reference."""
        if annotation is None:
            return None
        written = annotation.named_children[0] if annotation.named_children else None
        if written is not None and written.type == "generic_type":
            written = written.child_by_field_name("name")
        if written is None or written.type != "type_identifier":
            return None
        text = _text(written, content)
        if text in class_nodes:
            return ("local", text)
        if text in bindings and bindings[text][0] != "mongoose":
            return ("import", *bindings[text])
        return None

    def own_class(node):
        while node is not None and node.type not in (
            "class_declaration",
            "abstract_class_declaration",
            "class",
        ):
            node = node.parent
        return node

    def own_method(node):
        while node is not None and node.type != "method_definition":
            if node.type in ("class_body", "program"):
                return None
            node = node.parent
        return node

    repository_classes, stars = {}, []
    typed = {}  # {class node id: {property: class reference}}
    for cname, node in class_nodes.items():
        base = None
        for heritage in node.named_children:
            if heritage.type != "class_heritage":
                continue
            for clause in heritage.named_children:
                value = clause.child_by_field_name("value")
                if clause.type == "extends_clause" and value is not None:
                    if value.type == "identifier":
                        text = _text(value, content)
                        if text in class_nodes:
                            base = ("local", text)
                        elif text in bindings and bindings[text][0] != "mongoose":
                            base = ("import", *bindings[text])
        body = node.child_by_field_name("body")
        fields, super_args, methods, effects, calls = {}, (), set(), {}, {}
        props = {}
        for member in body.named_children if body is not None else ():
            if member.type == "public_field_definition":
                found = type_ref(member.child_by_field_name("type"))
                value = _unwrap(member.child_by_field_name("value"))
                built = (
                    value.child_by_field_name("constructor")
                    if found is None
                    and value is not None
                    and value.type == "new_expression"
                    else None
                )
                if built is not None and built.type == "identifier":
                    # private repo = new UserRepository()
                    text = _text(built, content)
                    if text in class_nodes:
                        found = ("local", text)
                    elif text in bindings and bindings[text][0] != "mongoose":
                        found = ("import", *bindings[text])
                if found is not None:
                    props[_text(member.child_by_field_name("name"), content)] = found
            if member.type != "method_definition":
                continue
            mname = _text(member.child_by_field_name("name"), content)
            if mname != "constructor":
                methods.add(mname)
                continue
            params = member.child_by_field_name("parameters")
            names = []
            for index, param in enumerate(
                p
                for p in (params.named_children if params is not None else ())
                if p.type in ("required_parameter", "optional_parameter")
            ):
                pattern = param.child_by_field_name("pattern")
                pname = _text(pattern, content) if pattern is not None else None
                names.append(pname)
                if pname and any(
                    c.type in ("accessibility_modifier", "readonly")
                    for c in param.children
                ):
                    fields[pname] = index
                    found = type_ref(param.child_by_field_name("type"))
                    if found is not None:
                        props[pname] = found
            for call in _descendants(member, "call_expression"):
                function = call.child_by_field_name("function")
                if function is not None and function.type == "super":
                    _, _, args = _call_parts(call, content)
                    found = []
                    for arg in args:
                        arg = _unwrap(arg)
                        text = _text(arg, content) if arg is not None else ""
                        if (
                            arg is not None
                            and arg.type == "identifier"
                            and text in names
                        ):
                            found.append(("param", names.index(text)))
                        else:
                            ref = receiver_ref(arg)
                            found.append(("model", ref) if ref is not None else None)
                    super_args = tuple(found)
            for assignment in _descendants(member, "assignment_expression"):
                left = assignment.child_by_field_name("left")
                right = _unwrap(assignment.child_by_field_name("right"))
                if (
                    left is not None
                    and left.type == "member_expression"
                    and _text(left.child_by_field_name("object"), content) == "this"
                    and right is not None
                    and right.type == "identifier"
                    and _text(right, content) in names
                ):
                    fields[_text(left.child_by_field_name("property"), content)] = (
                        names.index(_text(right, content))
                    )
        typed[node.id] = props
        if base is None and not fields:
            continue
        for call in _descendants(node, "call_expression"):
            if getattr(own_class(call), "id", None) != node.id:
                continue
            method, receiver, _ = _call_parts(call, content)
            holder = own_method(call)
            if holder is None or receiver is None:
                continue
            hname = _text(holder.child_by_field_name("name"), content)
            if receiver.type == "this":
                calls.setdefault(hname, set()).add(method)
            elif (
                receiver.type == "member_expression"
                and _text(receiver.child_by_field_name("object"), content) == "this"
                and method in MONGOOSE_READS | MONGOOSE_WRITES | MONGOOSE_READ_WRITES
            ):
                effects.setdefault(hname, set()).add(
                    (
                        _text(receiver.child_by_field_name("property"), content),
                        method in MONGOOSE_READS | MONGOOSE_READ_WRITES,
                        method in MONGOOSE_WRITES | MONGOOSE_READ_WRITES,
                    )
                )
        # const doc = new this.field(data); doc.save(): a write.
        for declarator in _descendants(node, "variable_declarator"):
            value = _unwrap(declarator.child_by_field_name("value"))
            target = declarator.child_by_field_name("name")
            holder = own_method(declarator)
            if (
                value is None
                or value.type != "new_expression"
                or target is None
                or target.type != "identifier"
                or holder is None
                or getattr(own_class(declarator), "id", None) != node.id
            ):
                continue
            built = value.child_by_field_name("constructor")
            if (
                built is None
                or built.type != "member_expression"
                or _text(built.child_by_field_name("object"), content) != "this"
            ):
                continue
            variable = _text(target, content)
            saved = any(
                _call_parts(call, content)[0] == "save"
                and _call_parts(call, content)[1] is not None
                and _text(_call_parts(call, content)[1], content) == variable
                for call in _descendants(holder, "call_expression")
            )
            if saved:
                effects.setdefault(
                    _text(holder.child_by_field_name("name"), content), set()
                ).add(
                    (_text(built.child_by_field_name("property"), content), False, True)
                )
        repository_classes[cname] = MongooseClass(
            cname,
            base,
            fields,
            super_args,
            frozenset(methods),
            {k: tuple(sorted(v)) for k, v in effects.items()},
            {k: tuple(sorted(v)) for k, v in calls.items()},
        )
    for node in root.named_children:
        declaration = (
            node.child_by_field_name("declaration")
            if node.type == "export_statement"
            else None
        )
        if declaration is not None and declaration.type in (
            "class_declaration",
            "abstract_class_declaration",
        ):
            name = _text(declaration.child_by_field_name("name"), content)
            exports.setdefault(name, ("class", name))
        elif node.type == "export_statement":
            source = _script_string(node.child_by_field_name("source"), content)
            if source and not any(
                c.type in ("export_clause", "namespace_export")
                for c in node.named_children
            ):
                stars.append(source)
            value = node.child_by_field_name("value")
            if value is not None and value.type == "identifier":
                if _text(value, content) in class_nodes:
                    exports["default"] = ("class", _text(value, content))
            for clause in node.named_children:
                if clause.type != "export_clause" or node.child_by_field_name("source"):
                    continue
                for spec in clause.named_children:
                    # A comment in the braces is a named child too.
                    if spec.type != "export_specifier":
                        continue
                    local = _text(spec.child_by_field_name("name"), content)
                    alias = spec.child_by_field_name("alias")
                    if local in class_nodes:
                        exported = _text(alias, content) if alias is not None else local
                        exports[exported] = ("class", local)

    def property_use(receiver, call):
        """("field", ...) or ("typed", ...) for ``this.p.m()`` in a class."""
        owner = own_class(receiver)
        if owner is None or owner.type == "class":
            return None
        cname = _text(owner.child_by_field_name("name"), content)
        prop = _text(receiver.child_by_field_name("property"), content)
        method, _, _ = _call_parts(call, content)
        ref = typed.get(owner.id, {}).get(prop)
        if ref is not None:
            return ("typed", ref, method)
        if (
            cname in repository_classes
            and method in MONGOOSE_READS | MONGOOSE_WRITES | MONGOOSE_READ_WRITES
        ):
            return ("field", cname, prop)
        return None

    uses = []
    for call in _descendants(root, "call_expression"):
        method, receiver, args = _call_parts(call, content)
        if receiver is None:
            continue
        found = None
        if (
            receiver.type == "member_expression"
            and _text(receiver.child_by_field_name("object"), content) == "this"
            and receiver_ref(receiver) is None
        ):
            found = property_use(receiver, call)
        elif receiver.type == "this":
            owner = own_class(call)
            if (
                owner is not None
                and owner.type != "class"
                and _text(owner.child_by_field_name("name"), content)
                in repository_classes
                and this_model(call) is None
            ):
                found = (
                    "typed",
                    ("local", _text(owner.child_by_field_name("name"), content)),
                    method,
                )
        if found is not None:
            kind = found[0]
            fixed = kind == "field"
            where = _call_function(call).child_by_field_name("property")
            uses.append(
                MongooseUse(
                    file,
                    _innermost(definitions, file, call),
                    found,
                    fixed and method in MONGOOSE_READS | MONGOOSE_READ_WRITES,
                    fixed and method in MONGOOSE_WRITES | MONGOOSE_READ_WRITES,
                    where.start_point.row + 1,
                    where.start_point.column,
                )
            )
            continue
        if method == "pluralize" and mongoose_root(receiver) and args:
            pluralize = "off" if args[0].type in ("null", "undefined") else UNKNOWN
            continue
        if (
            mongoose
            and method == "set"
            and receiver.type == "identifier"
            and len(args) == 2
        ):
            if (
                _script_string(args[0], content) == "collection"
                and _text(receiver, content) in schemas
            ):
                text = _script_string(args[1], content)
                schemas[_text(receiver, content)] = text or UNKNOWN
            continue
        if method not in MONGOOSE_READS | MONGOOSE_WRITES | MONGOOSE_READ_WRITES:
            continue
        target = this_model(call) if receiver.type == "this" else receiver_ref(receiver)
        if target is None:
            continue
        where = _call_function(call).child_by_field_name("property")
        uses.append(
            MongooseUse(
                file,
                _innermost(definitions, file, call),
                target,
                method in MONGOOSE_READS | MONGOOSE_READ_WRITES,
                method in MONGOOSE_WRITES | MONGOOSE_READ_WRITES,
                where.start_point.row + 1,
                where.start_point.column,
            )
        )
    if not (models or uses or exports or pluralize or repository_classes or stars):
        return None
    return MongooseFile(
        tuple(models),
        tuple(uses),
        schemas,
        exports,
        pluralize,
        repository_classes,
        tuple(stars),
    )


def mongoose_majors(specs):
    """The pluralize variants (MONGOOSE_MAJORS) the ``mongoose`` version
    specifiers of the package manifests allow: every major a specifier
    names, all of them when none does."""
    found = set()
    for spec in specs:
        numbers = re.findall(r"(?:^|[\s|^~>=<v]|\|\|)(\d+)(?:\.|\s|$|\b)", spec)
        if not numbers:
            return set(MONGOOSE_MAJORS)
        found.update(min(max(int(n), 5), 7) for n in numbers)
    return found or set(MONGOOSE_MAJORS)


def resolve_mongoose(files, majors=None, resolve=None, scope=None):
    """({(file, index): (collection, how, base key or None)}, {(file,
    index): reason}, resolve_use) over the MongooseFile of each file.
    ``how`` is "explicit" (the collection argument), "schema" (the schema's
    collection option) or "default" (the model name pluralized as every
    allowed mongoose major does). A discriminator takes its base's
    collection. ``resolve_use(use)`` gives a use's model key, or the reason
    it has none: "package", "not_a_model" or "ambiguous". A ("field", ...)
    use has no model ("field") unless its class passes one to ``super``.
    A ("typed", ...) use gives [(model key or reason, reads, writes)] for
    the method it calls, inherited from the class's bases, or the reason it
    has none: "package" (not a class that may hold a model),
    "declared_method" (the class's own method, whose body carries the
    uses), "method_not_found" or "no_model_access"."""
    majors = majors or set(MONGOOSE_MAJORS)
    resolve = resolve or (lambda file, module: None)
    scope = scope or (lambda file: "")
    by_name = {}
    for file, found in sorted(files.items()):
        for index, model in enumerate(found.models):
            by_name.setdefault(model.name, []).append((file, index))
    pluralize = {f.pluralize for f in files.values() if f.pluralize is not None}

    starred = {}

    def export(file, name, depth=0):
        """What ``file`` exports as ``name``, following re-exports. Of
        ``export *`` modules, only one may export the name, as in ES
        modules, where an ambiguous star export is no export."""
        found = files.get(file)
        if found is None or depth > 8:
            return None
        value = found.exports.get(name)
        if value is not None and value[0] == "import":
            target = resolve(file, value[1])
            return None if target is None else export(target, value[2], depth + 1)
        if value is None and name != "default" and found.stars:
            if (file, name) not in starred:
                starred[file, name] = None  # a cycle of star exports
                hits = []
                for source in found.stars:
                    target = resolve(file, source)
                    hit = None if target is None else export(target, name, depth + 1)
                    if hit is not None and hit not in hits:
                        hits.append(hit)
                starred[file, name] = hits[0] if len(hits) == 1 else None
            return starred[file, name]
        return None if value is None else (file, value)

    def model_key(file, ref):
        kind = ref[0]
        if kind == "model":
            return (file, ref[1])
        if kind == "name":
            keys = by_name.get(ref[1], [])
            own = [k for k in keys if scope(k[0]) == scope(file)]
            keys = own or keys
            if len(keys) > 1:
                # One model registered in several places (Nest's forFeature
                # in each module) is one model when they name one collection.
                found = {(collection(k) or (None,))[0] for k in keys}
                if len(found) == 1 and None not in found:
                    return keys[0]
            return (
                keys[0] if len(keys) == 1 else ("ambiguous" if keys else "not_a_model")
            )
        target = resolve(file, ref[1])
        if target is None:
            return "package"
        value = export(target, ref[2])
        if value is None or value[1][0] != "model":
            return "not_a_model"
        return (value[0], value[1][1])

    def option(file, value, depth=0):
        """A collection option, following options imported from a file."""
        if not isinstance(value, tuple):
            return value
        target = resolve(file, value[1])
        found = None if target is None or depth > 8 else export(target, value[2])
        if found is None or found[1][0] != "options":
            return UNKNOWN
        return option(found[0], found[1][1], depth + 1)

    def schema_collection(file, ref, depth=0):
        if ref is UNKNOWN or depth > 8:
            return UNKNOWN
        if ref[0] == "inline":
            return option(file, ref[1])
        if ref[0] == "local":
            return option(file, files[file].schemas.get(ref[1], UNKNOWN))
        target = resolve(file, ref[1])
        value = None if target is None else export(target, ref[2])
        if value is None:
            return UNKNOWN
        where, (kind, *rest) = value
        if kind == "schema":
            return option(where, files[where].schemas.get(rest[0], UNKNOWN))
        if kind == "schema-inline":
            return option(where, rest[0])
        return UNKNOWN

    tables, unresolved = {}, {}

    def collection(key, seen=()):
        if key in tables or key in unresolved:
            return tables.get(key)
        file, index = key
        model = files[file].models[index]
        if model.base is not None:
            base = model_key(file, model.base)
            if not isinstance(base, tuple) or base in seen:
                unresolved[key] = "base"
                return None
            found = collection(base, (*seen, key))
            if found is None:
                unresolved[key] = "base"
                return None
            tables[key] = (found[0], found[1], base)
            return tables[key]
        if model.collection is UNKNOWN:
            unresolved[key] = "collection"
        elif model.collection is not None:
            tables[key] = (model.collection, "explicit", None)
        else:
            option = schema_collection(file, model.schema)
            if option is UNKNOWN:
                unresolved[key] = "schema"
            elif option is not None:
                tables[key] = (option, "schema", None)
            elif UNKNOWN in pluralize:
                unresolved[key] = "pluralize"
            elif "off" in pluralize:
                tables[key] = (model.name, "default", None)
            else:
                names = {mongoose_pluralize(model.name, m) for m in majors}
                if len(names) == 1:
                    tables[key] = (names.pop(), "default", None)
                else:
                    unresolved[key] = "version"
        return tables.get(key)

    for file, found in sorted(files.items()):
        for index in range(len(found.models)):
            collection((file, index))

    def class_of(file, ref):
        """(file, class name) of a class reference, when that class may
        hold a model in a field."""
        if ref is None:
            return None
        if ref[0] == "local":
            where, name = file, ref[1]
        else:
            target = resolve(file, ref[1])
            value = None if target is None else export(target, ref[2])
            if value is None or value[1][0] != "class":
                return None
            where, name = value[0], value[1][1]
        return (where, name) if name in (files[where].classes or {}) else None

    def cls(key):
        return files[key[0]].classes[key[1]]

    def field_param(key, field, depth=0):
        """The constructor parameter of ``key`` that ends up in ``field``."""
        c = cls(key)
        if field in c.fields:
            return c.fields[field]
        base = class_of(key[0], c.base)
        if base is None or depth > 8:
            return None
        index = field_param(base, field, depth + 1)
        arg = (
            c.super_args[index]
            if index is not None and index < len(c.super_args)
            else None
        )
        return arg[1] if arg is not None and arg[0] == "param" else None

    def field_model(key, field, depth=0):
        """The model key (or a reason) that the class ``key`` holds in
        ``field`` because its constructor passes it to ``super``."""
        c = cls(key)
        if field in c.fields or depth > 8:
            return None
        base = class_of(key[0], c.base)
        if base is None:
            return None
        index = field_param(base, field)
        if index is None:
            return field_model(base, field, depth + 1)
        arg = c.super_args[index] if index < len(c.super_args) else None
        if arg is None or arg[0] != "model":
            return None
        return model_key(key[0], arg[1])

    def dispatch(key, method, depth=0):
        """The class that ``method`` on an instance of ``key`` runs from."""
        while key is not None and depth <= 8:
            if method in cls(key).methods:
                return key
            key = class_of(key[0], cls(key).base)
            depth += 1
        return None

    def effects(key, method):
        """{model key or reason: [reads, writes]} of ``method`` run on an
        instance of ``key``, through the methods it calls on ``this``."""
        found, seen, todo = {}, set(), [method]
        while todo:
            name = todo.pop()
            if name in seen:
                continue
            seen.add(name)
            where = dispatch(key, name)
            if where is None:
                continue
            for field, reads, writes in cls(where).effects.get(name, ()):
                model = field_model(key, field)
                if model is None:
                    continue
                flags = found.setdefault(model, [False, False])
                flags[0] |= reads
                flags[1] |= writes
            todo.extend(cls(where).calls.get(name, ()))
        return found

    holding = {}

    def holds_model(key):
        """Whether the class, or a base, calls model methods on a field
        that holds a model for instances of ``key``."""
        if key not in holding:
            holding[key] = False
            fields, where, depth = set(), key, 0
            while where is not None and depth <= 8:
                for found in cls(where).effects.values():
                    fields.update(field for field, _, _ in found)
                where = class_of(where[0], cls(where).base)
                depth += 1
            holding[key] = any(field_model(key, f) is not None for f in fields)
        return holding[key]

    def resolve_use(use):
        kind = use.target[0]
        if kind == "field":
            found = field_model((use.file, use.target[1]), use.target[2])
            return "field" if found is None else found
        if kind != "typed":
            return model_key(use.file, use.target)
        key = class_of(use.file, use.target[1])
        method = use.target[2]
        if key is None or not holds_model(key):
            return "package"
        if method in cls(key).methods:
            return "declared_method"
        if dispatch(key, method) is None:
            return "method_not_found"
        found = effects(key, method)
        return [(k, r, w) for k, (r, w) in sorted(found.items(), key=str)] or (
            "no_model_access"
        )

    return tables, unresolved, resolve_use


# Doctrine ORM: entity mappings (attributes, docblock annotations, XML),
# repositories and EntityManager calls -------------------------------------

DOCTRINE_MAPPING = "Doctrine\\ORM\\Mapping\\"
DOCTRINE_FINDERS = {"find", "findBy", "findOneBy", "findAll", "count", "matching"}
DOCTRINE_REPOSITORY_BASES = {
    "Doctrine\\ORM\\EntityRepository",
    "Doctrine\\Bundle\\DoctrineBundle\\Repository\\ServiceEntityRepository",
    "Doctrine\\Persistence\\ObjectRepository",
}
# Methods a repository calls on itself that read its entity's table.
DOCTRINE_SELF_READS = DOCTRINE_FINDERS | {
    "createQueryBuilder",
    "createResultSetMappingBuilder",
}


def _doctrine_finder(method):
    """A built-in or Doctrine 2 magic finder (``findOneByEmail``)."""
    return method in DOCTRINE_FINDERS or bool(
        re.match(r"(?:findBy|findOneBy|countBy)[A-Z]", method or "")
    )


@dataclass(frozen=True)
class DoctrineClass:
    """A PHP class, or an XML ``<entity>`` (``file`` is the XML file and
    ``class_id`` None). ``kind`` is "entity", "mapped" (mapped superclass),
    "embeddable" or None; ``table`` is the literal table name, None when
    unset, PLACEHOLDER when not fixed; ``inheritance`` is the literal
    InheritanceType or PLACEHOLDER."""

    file: str
    class_id: str | None
    path: str
    superclass: str | None
    kind: str | None
    table: str | None
    inheritance: str | None
    repository: str | None  # the entity's repositoryClass
    repository_of: str | None  # parent::__construct($registry, X::class)
    join_tables: tuple  # ((name, line), ...)
    line: int
    column: int
    methods: tuple = ()  # the methods the class declares


@dataclass(frozen=True)
class DoctrineUse:
    """A read or write of an entity (``entity``) or of a repository's entity
    (``repository``), both fully qualified. ``finder`` is the method of a
    finder call on a typed repository, which a repository that declares a
    method of that name answers itself."""

    file: str
    caller_id: str | None
    entity: str | None
    repository: str | None
    reads: bool
    writes: bool
    line: int
    column: int
    finder: str | None = None
    how: str = "call"  # "call", or "dql" when ``entity`` is as DQL writes it


def _doc_annotations(text):
    """[(name, positional args, {key: raw value})] of a docblock's top-level
    ``@Name(...)`` annotations; values keep their quotes."""
    found, i = [], 0
    while True:
        match = re.compile(r"@([A-Za-z_\\][\w\\]*)").search(text, i)
        if match is None:
            return found
        i = match.end()
        j = i
        while j < len(text) and text[j] in " \t":
            j += 1
        args, named = [], {}
        if j < len(text) and text[j] == "(":
            depth, k, quote, start, parts = 0, j, None, j + 1, []
            while k < len(text):
                c = text[k]
                if quote:
                    if c == quote:
                        quote = None
                elif c in "\"'":
                    quote = c
                elif c in "({[":
                    depth += 1
                elif c in ")}]":
                    depth -= 1
                    if depth == 0:
                        parts.append(text[start:k])
                        break
                elif c == "," and depth == 1:
                    parts.append(text[start:k])
                    start = k + 1
                k += 1
            i = k + 1
            for part in parts:
                part = re.sub(r"\s*\*\s*", " ", part).strip()
                key = re.match(r"(\w+)\s*[=:]\s*(.*)$", part, re.S)
                if key:
                    named[key.group(1)] = key.group(2).strip()
                elif part:
                    args.append(part)
        found.append((match.group(1), args, named))


def _quoted(raw):
    """The text of a "..." or '...' annotation value, else None."""
    match = re.fullmatch(r"\"([^\"]*)\"|'([^']*)'", (raw or "").strip())
    return None if match is None else (match.group(1) or match.group(2) or "")


def extract_php_doctrine(tree, content, file, definitions):
    """(classes, uses, renames) of one PHP file: Doctrine mappings of its
    classes, reads and writes of entities and repositories, and whether a
    metadata listener renames tables (``setPrimaryTable``/``setTableName``)."""
    classes, uses = [], []
    renames = False
    namespace, imports = "", {}

    def resolve(written):
        if not written:
            return None
        written = written.strip()
        if written.startswith("\\"):
            return written[1:]
        if written in ("self", "static", "parent"):
            return None
        head, _, rest = written.partition("\\")
        if head in imports:
            return imports[head] + ("\\" + rest if rest else "")
        return f"{namespace}\\{written}" if namespace else written

    def use_clauses(declaration):
        prefix = ""
        for child in declaration.named_children:
            if child.type == "namespace_name":
                prefix = _text(child, content) + "\\"
            elif child.type == "namespace_use_clause":
                add_clause(child, "")
            elif child.type == "namespace_use_group":
                for clause in child.named_children:
                    if clause.type == "namespace_use_clause":
                        add_clause(clause, prefix)

    def add_clause(clause, prefix):
        if any(c.type in ("function", "const") for c in clause.children):
            return
        alias = clause.child_by_field_name("alias")
        target = next(
            (c for c in clause.named_children if c.type in ("qualified_name", "name")),
            None,
        )
        if target is None:
            return
        path = (prefix + _text(target, content)).lstrip("\\")
        local = _text(alias, content) if alias is not None else path.rpartition("\\")[2]
        imports[local] = path

    def mapping(written):
        """The Doctrine mapping class an attribute or annotation names."""
        path = resolve(written)
        if path and path.startswith(DOCTRINE_MAPPING):
            return path[len(DOCTRINE_MAPPING) :]
        # Doctrine 2's simple annotation reader takes unimported names.
        if written in ("Entity", "Table", "MappedSuperclass", "Embeddable",
                       "InheritanceType", "JoinTable") and written not in imports:  # fmt: skip
            return written
        return None

    def class_of(node):
        """The class an ``X::class`` expression names."""
        if node is not None and node.type == "class_constant_access_expression":
            parts = node.named_children
            if len(parts) == 2 and _text(parts[1], content) == "class":
                return resolve(_text(parts[0], content))
        literal = _php_literal(node, content)
        return literal.lstrip("\\") if literal else None

    def type_of(node):
        """The class a parameter or property type names, if one."""
        for child in node.named_children if node is not None else ():
            if child.type == "named_type":
                return resolve(_text(child, content))
            if child.type == "optional_type":
                return type_of(child)
        return None

    def read_class(node):
        nonlocal renames
        name = node.child_by_field_name("name")
        if name is None:
            return
        path = (
            f"{namespace}\\{_text(name, content)}"
            if namespace
            else _text(name, content)
        )
        base = next((c for c in node.named_children if c.type == "base_clause"), None)
        superclass = (
            resolve(_text(base.named_children[0], content))
            if base is not None and base.named_children
            else None
        )
        kind = table = inheritance = repository = repository_of = None
        join_tables = []
        found = []  # (mapping, positional, named) with values as raw text
        for group in _descendants(node, "attribute_list"):
            if group.parent != node:
                continue
            for attribute in _descendants(group, "attribute"):
                written = next(
                    (
                        c
                        for c in attribute.named_children
                        if c.type in ("name", "qualified_name")
                    ),
                    None,
                )
                args, named = [], {}
                arguments = attribute.child_by_field_name("parameters") or next(
                    (c for c in attribute.named_children if c.type == "arguments"), None
                )
                for argument in (
                    arguments.named_children if arguments is not None else ()
                ):
                    if argument.type != "argument":
                        continue
                    key = next(
                        (c for c in argument.named_children if c.type == "name"), None
                    )
                    value = (
                        argument.named_children[-1] if argument.named_children else None
                    )
                    if key is not None and key != value:
                        named[_text(key, content)] = value
                    else:
                        args.append(value)
                found.append(
                    (mapping(_text(written, content) if written else None), args, named)
                )
        previous = node.prev_named_sibling
        docblock = (
            _text(previous, content)
            if previous is not None
            and previous.type == "comment"
            and _text(previous, content).startswith("/**")
            else ""
        )
        for written, args, named in _doc_annotations(docblock):
            found.append((mapping(written), args, named))

        def literal(value):
            if value is None:
                return None
            if isinstance(value, str):
                text = _quoted(value)
                return PLACEHOLDER if text is None else text
            text = _php_literal(value, content)
            return PLACEHOLDER if text is None else text

        def class_value(value):
            if value is None:
                return None
            if isinstance(value, str):
                text = _quoted(value)
                if text is not None:
                    return text.lstrip("\\")
                match = re.fullmatch(r"([\w\\]+)::class", value.strip())
                return resolve(match.group(1)) if match else None
            return class_of(value)

        for which, args, named in found:
            if which == "Entity":
                kind = "entity"
                repository = class_value(named.get("repositoryClass"))
            elif which == "MappedSuperclass":
                kind = kind or "mapped"
                repository = repository or class_value(named.get("repositoryClass"))
            elif which == "Embeddable":
                kind = kind or "embeddable"
            elif which == "Table":
                table = literal(named.get("name", args[0] if args else None))
            elif which == "InheritanceType":
                inheritance = literal(named.get("value", args[0] if args else None))
        body = node.child_by_field_name("body")
        # Join tables on the properties: #[ORM\JoinTable(name: '...')].
        for member in body.named_children if body is not None else ():
            if member.type != "property_declaration":
                continue
            entries = []
            for group in member.named_children:
                if group.type == "attribute_list":
                    for attribute in _descendants(group, "attribute"):
                        written = next(
                            (
                                c
                                for c in attribute.named_children
                                if c.type in ("name", "qualified_name")
                            ),
                            None,
                        )
                        if (
                            written is not None
                            and mapping(_text(written, content)) == "JoinTable"
                        ):
                            arguments = next(
                                (
                                    c
                                    for c in attribute.named_children
                                    if c.type == "arguments"
                                ),
                                None,
                            )
                            for argument in (
                                arguments.named_children if arguments else ()
                            ):
                                key = next(
                                    (
                                        c
                                        for c in argument.named_children
                                        if c.type == "name"
                                    ),
                                    None,
                                )
                                if key is None or _text(key, content) == "name":
                                    entries.append(literal(argument.named_children[-1]))
                                    break
            doc = member.prev_named_sibling
            if doc is not None and doc.type == "comment":
                for written, args, named in _doc_annotations(_text(doc, content)):
                    if mapping(written) == "JoinTable":
                        entries.append(
                            literal(named.get("name", args[0] if args else None))
                        )
            for entry in entries:
                if entry and entry is not PLACEHOLDER:
                    join_tables.append((entry, member.start_point.row + 1))
        for call in _descendants(node, "scoped_call_expression"):
            if (
                _text(call.child_by_field_name("scope"), content) == "parent"
                and _text(call.child_by_field_name("name"), content) == "__construct"
            ):
                for argument in _php_arguments(call)[1:2]:
                    repository_of = class_of(argument)
        classes.append(
            DoctrineClass(
                file,
                _innermost(definitions, file, name),
                path,
                superclass,
                kind,
                table,
                inheritance,
                repository,
                repository_of,
                tuple(join_tables),
                name.start_point.row + 1,
                name.start_point.column,
                tuple(
                    _text(m.child_by_field_name("name"), content)
                    for m in (body.named_children if body is not None else ())
                    if m.type == "method_declaration"
                ),
            )
        )
        # Uses in the class's methods.
        properties = {}
        for member in body.named_children if body is not None else ():
            if member.type == "property_declaration":
                kind_of = type_of(member)
                for element in member.named_children:
                    if element.type == "property_element":
                        variable = (
                            element.child_by_field_name("name")
                            or element.named_children[0]
                        )
                        properties[_text(variable, content).lstrip("$")] = kind_of
            elif member.type == "method_declaration":
                parameters = member.child_by_field_name("parameters")
                for parameter in parameters.named_children if parameters else ():
                    if parameter.type == "property_promotion_parameter":
                        variable = parameter.child_by_field_name("name") or next(
                            (
                                c
                                for c in parameter.named_children
                                if c.type == "variable_name"
                            ),
                            None,
                        )
                        if variable is not None:
                            properties[_text(variable, content).lstrip("$")] = type_of(
                                parameter
                            )
        is_repository = (
            repository_of is not None or superclass in DOCTRINE_REPOSITORY_BASES
        )
        for method in body.named_children if body is not None else ():
            if method.type != "method_declaration":
                continue
            variables = {}
            parameters = method.child_by_field_name("parameters")
            for parameter in parameters.named_children if parameters else ():
                variable = next(
                    (c for c in parameter.named_children if c.type == "variable_name"),
                    None,
                )
                if variable is not None:
                    variables[_text(variable, content)] = type_of(parameter)
            for assignment in _descendants(method, "assignment_expression"):
                left = assignment.child_by_field_name("left")
                right = assignment.child_by_field_name("right")
                if (
                    left is not None
                    and left.type == "variable_name"
                    and right is not None
                ):
                    created = (
                        resolve(
                            _text(
                                right.child_by_field_name("class")
                                or right.named_children[0],
                                content,
                            )
                        )
                        if right.type == "object_creation_expression"
                        and right.named_children
                        else None
                    )
                    name_ = _text(left, content)
                    if name_ in variables and variables[name_] != created:
                        variables[name_] = None
                    else:
                        variables[name_] = created
            walk_method(method, path, is_repository, properties, variables)

    def receiver_type(node, properties, variables):
        if node is None:
            return None
        if node.type == "variable_name":
            return variables.get(_text(node, content))
        if node.type == "member_access_expression":
            target = node.child_by_field_name("object")
            if target is not None and _text(target, content) == "$this":
                return properties.get(_text(node.child_by_field_name("name"), content))
        return None

    def use(call, entity, repository, reads, writes, finder=None, how="call"):
        where = call.child_by_field_name("name") or call
        uses.append(
            DoctrineUse(
                file,
                _innermost(definitions, file, call),
                entity,
                repository,
                reads,
                writes,
                where.start_point.row + 1,
                where.start_point.column,
                finder,
                how,
            )
        )

    def chain(call):
        names, node = [], call
        while node.parent is not None and node.parent.type == "member_call_expression":
            if node.parent.child_by_field_name("object") != node:
                break
            node = node.parent
            names.append(_text(node.child_by_field_name("name"), content))
        return names

    def walk_method(method, path, is_repository, properties, variables):
        nonlocal renames
        for call in _descendants(method, "member_call_expression"):
            name = _text(call.child_by_field_name("name"), content)
            target = call.child_by_field_name("object")
            arguments = _php_arguments(call)
            if name in ("setPrimaryTable", "setTableName"):
                renames = True
            elif name in ("createQuery", "setDQL") and len(arguments) == 1:
                text = _php_sql_text(arguments[0], content, classes=resolve)
                if text is not None:
                    reads, writes = dql_entities(text)
                    for entity in sorted(set(reads) | set(writes)):
                        use(
                            call,
                            entity,
                            None,
                            entity in reads,
                            entity in writes,
                            None,
                            "dql",
                        )
            elif name == "getRepository" and arguments:
                entity = class_of(arguments[0])
                following = chain(call)
                if entity and following and _doctrine_finder(following[0]):
                    use(call, entity, None, True, False)
            elif name in ("from", "update", "delete") and arguments:
                entity = class_of(arguments[0])
                if entity and arguments[0].type == "class_constant_access_expression":
                    use(call, entity, None, name == "from", name != "from")
            elif (
                name in ("find", "getReference", "getPartialReference")
                and len(arguments) >= 2
            ):
                entity = class_of(arguments[0])
                if entity and arguments[0].type == "class_constant_access_expression":
                    use(call, entity, None, True, False)
            elif name in ("persist", "remove") and len(arguments) == 1:
                entity = receiver_type(arguments[0], properties, variables)
                if entity:
                    use(call, entity, None, False, True)
            elif target is not None and _text(target, content) == "$this":
                if is_repository and name in DOCTRINE_SELF_READS:
                    following = chain(call)
                    writes = name == "createQueryBuilder" and any(
                        m in ("update", "delete") for m in following
                    )
                    use(call, None, path, not writes or "select" in following, writes)
            elif _doctrine_finder(name):
                kind = receiver_type(target, properties, variables)
                if kind:
                    use(call, None, kind, True, False, name)

    def walk(node):
        nonlocal namespace
        for child in node.named_children:
            if child.type == "namespace_definition":
                name = child.child_by_field_name("name")
                namespace = _text(name, content) if name is not None else ""
                imports.clear()
                body = child.child_by_field_name("body")
                if body is not None:
                    walk(body)
                continue
            if child.type == "namespace_use_declaration":
                use_clauses(child)
                continue
            if child.type == "class_declaration":
                read_class(child)
                continue
            walk(child)

    walk(tree.root_node)
    return classes, uses, renames


def doctrine_xml(path, content):
    """The DoctrineClass entries of a ``*.orm.xml`` mapping file."""
    import xml.etree.ElementTree as ElementTree

    try:
        root = ElementTree.fromstring(content)
    except ElementTree.ParseError:
        return []
    found = []
    for element in root.iter():
        tag = element.tag.rpartition("}")[2]
        kind = {
            "entity": "entity",
            "mapped-superclass": "mapped",
            "embeddable": "embeddable",
        }.get(tag)
        if kind is None or not element.get("name"):
            continue
        joins = tuple(
            (j.get("name"), 0)
            for j in element.iter()
            if j.tag.rpartition("}")[2] == "join-table" and j.get("name")
        )
        found.append(
            DoctrineClass(
                path,
                None,
                element.get("name").lstrip("\\"),
                None,
                kind,
                element.get("table"),
                element.get("inheritance-type"),
                (element.get("repository-class") or "").lstrip("\\") or None,
                None,
                joins,
                0,
                0,
            )
        )
    return found


def doctrine_table_name(class_path, strategy, number_aware=True):
    """A Doctrine naming strategy's ``classToTableName``: "default" keeps the
    short class name; "underscore" lowercases it with ``_`` before each
    capital that follows a lowercase letter (or a digit, number aware)."""
    short = class_path.rpartition("\\")[2]
    if strategy == "default":
        return short
    pattern = r"(?<=[a-z0-9])([A-Z])" if number_aware else r"(?<=[a-z])([A-Z])"
    return re.sub(pattern, r"_\1", short).lower()


def doctrine_strategies(configured, php_sources, majors):
    """The (strategy, number_aware) choices a repository's Doctrine naming
    can be, or UNKNOWN. ``configured`` holds the ``naming_strategy`` service
    ids of the Symfony configuration; without one, a PHP bootstrap's ``new
    UnderscoreNamingStrategy(...)`` passed to ``setNamingStrategy`` counts,
    else DoctrineBundle's and the ORM's default. ``majors`` are the
    doctrine/orm majors in use: plain ``underscore`` is number aware only
    from ORM 3."""
    kinds = set()
    for service in configured:
        kinds.add(
            {
                "doctrine.orm.naming_strategy.default": "default",
                "doctrine.orm.naming_strategy.underscore": "underscore",
                "doctrine.orm.naming_strategy.underscore_number_aware": "number_aware",
            }.get(service, UNKNOWN)
        )
    if not kinds:
        text = "\n".join(php_sources)
        if "setNamingStrategy(" in text:
            created = re.findall(
                r"new\s+\\?(?:[\w\\]+\\)?UnderscoreNamingStrategy\s*\(([^)]*)\)", text
            )
            if len(set(created)) != 1 or "CASE_UPPER" in created[0]:
                return UNKNOWN
            kinds.add(
                "number_aware"
                if re.search(r"\btrue\b", created[0], re.I)
                else "underscore"
            )
        else:
            kinds.add("default")
    if len(kinds) != 1 or UNKNOWN in kinds:
        return UNKNOWN
    kind = kinds.pop()
    if kind == "default":
        return {("default", True)}
    if kind == "number_aware":
        return {("underscore", True)}
    return {("underscore", major >= 3) for major in majors or (2, 3)}


def resolve_doctrine(classes, strategies, renames=False):
    """({path: (DoctrineClass, table, how)}, {path: reason}, {repository
    path: entity path}) of the mapped entities. ``how`` is "explicit" (a
    Table name) or "default" (the naming strategy). Single-table subclasses
    take their root's table; XML mappings take precedence over the class."""
    php, xml, duplicates = {}, {}, set()
    for c in classes:
        target = xml if c.class_id is None and c.file.endswith(".xml") else php
        if c.path in target and target[c.path] != c:
            duplicates.add(c.path)
        target.setdefault(c.path, c)
    merged = {}
    for path in sorted(set(php) | set(xml)):
        own, mapped = php.get(path), xml.get(path)
        if mapped is not None and own is not None:
            mapped = replace(
                mapped,
                file=own.file,
                class_id=own.class_id,
                superclass=own.superclass,
                repository_of=own.repository_of,
                line=own.line,
                column=own.column,
            )
        merged[path] = mapped or own
    repositories = {}
    for c in merged.values():
        for repository, entity in ((c.path, c.repository_of), (c.repository, c.path)):
            if repository and entity:
                repositories.setdefault(repository, set()).add(entity)
    repositories = {r: e.pop() for r, e in repositories.items() if len(e) == 1}
    tables, unresolved = {}, {}

    def own_table(c):
        if c.table is PLACEHOLDER:
            return None, "table"
        if c.table:
            return (c.table, "explicit"), None
        if strategies is UNKNOWN:
            return None, "naming"
        names = {doctrine_table_name(c.path, s, n) for s, n in strategies}
        return ((names.pop(), "default"), None) if len(names) == 1 else (None, "naming")

    for path, c in merged.items():
        if c.kind != "entity":
            continue
        if renames:
            unresolved[path] = "metadata_listener"
            continue
        if path in duplicates:
            unresolved[path] = "duplicate"
            continue
        # The topmost entity ancestor with an inheritance type is the root.
        chain, seen, node = [], {path}, c
        while node.superclass in merged and node.superclass not in seen:
            seen.add(node.superclass)
            node = merged[node.superclass]
            if node.kind == "entity":
                chain.append(node)
        roots = [n for n in chain if n.inheritance]
        root = roots[-1] if roots else (c if c.inheritance else None)
        if root is not None and root.inheritance is PLACEHOLDER:
            unresolved[path] = "inheritance"
            continue
        source = (
            root
            if root is not None and root.inheritance.upper() == "SINGLE_TABLE"
            else c
        )
        found, reason = own_table(source)
        if found is None:
            unresolved[path] = reason
        else:
            tables[path] = (c, table_key(found[0]), found[1])
    return tables, unresolved, repositories


def dql_entities(text):
    """(reads, writes) of a DQL statement: the entity names (fully
    qualified, or ``Bundle:Entity`` aliases) its FROM, JOIN, UPDATE and
    DELETE clauses name. Association paths (``JOIN p.tags t``) are not
    entities, and names holding text the code does not fix are dropped."""
    text = re.sub(r"'(?:[^']|'')*'", "''", text)
    reads, writes = [], []
    for statement in text.split(" ;\n"):
        verb = (re.match(r"\s*(\w+)", statement) or [None, ""])[1].upper()
        refs = re.finditer(
            r"\b(FROM|JOIN|UPDATE|DELETE)\s+(?!FROM\b)"
            r"([A-Za-z_\\][\w\\]*(?::[\w\\]+)?[^\s,()]*)",
            statement,
            re.I,
        )
        for match in refs:
            keyword, name = match.group(1).upper(), match.group(2)
            if "." in name or PLACEHOLDER in name:
                continue
            name = name.lstrip("\\")
            written = (verb == "UPDATE" and keyword == "UPDATE") or (
                verb == "DELETE"
                and keyword in ("DELETE", "FROM")
                and not reads
                and not writes
            )
            (writes if written else reads).append(name)
    return tuple(dict.fromkeys(reads)), tuple(dict.fromkeys(writes))


MONGODB_READS = frozenset(
    "find findOne countDocuments estimatedDocumentCount count distinct "
    "aggregate watch indexes indexExists listIndexes findEach stats".split()
)
MONGODB_WRITES = frozenset(
    "insertOne insertMany insert updateOne updateMany update deleteOne "
    "deleteMany remove replaceOne bulkWrite save createIndex createIndexes "
    "dropIndex dropIndexes drop rename ensureIndex initializeOrderedBulkOp "
    "initializeUnorderedBulkOp".split()
)
_MONGODB_MODULES = ("mongodb", "mongoose", "mongoskin")


@dataclass(frozen=True)
class MongoCollectionUse:
    """A MongoDB driver collection a file opens by its literal name."""

    file: str
    caller_id: str | None
    collection: str
    reads: bool
    writes: bool
    line: int
    column: int


def _mongodb_handle(node, content, names=frozenset()):
    """Whether the expression is a database handle: ``x.db``,
    ``x.connection``, ``x.db(...)``, one of ``names``, or ``a || b`` /
    ``a ?? b`` of handles."""
    node = _unwrap(node)
    if node is None:
        return False
    if node.type == "identifier":
        return _text(node, content) in names
    if node.type == "member_expression":
        prop = _text(node.child_by_field_name("property"), content)
        return prop in ("db", "connection")
    if node.type == "call_expression":
        function = node.child_by_field_name("function")
        return (
            function is not None
            and function.type == "member_expression"
            and _text(function.child_by_field_name("property"), content) == "db"
        )
    if node.type == "binary_expression":
        operator = node.child_by_field_name("operator")
        return (
            operator is not None
            and operator.type in ("||", "??")
            and all(
                _mongodb_handle(node.child_by_field_name(side), content, names)
                for side in ("left", "right")
            )
        )
    return False


def _mongodb_handle_names(root, content, db_types):
    """(names the file binds only to database handles, names it binds to
    anything else). Declarations, plain assignments and ``Db`` type
    annotations bind; a declaration without a value or type binds nothing."""
    bindings = []
    for declarator in _descendants(root, "variable_declarator"):
        target = declarator.child_by_field_name("name")
        if target is None or target.type != "identifier":
            continue
        value = declarator.child_by_field_name("value")
        annotation = declarator.child_by_field_name("type")
        typed = (
            annotation is not None
            and _text(annotation, content).lstrip(": ") in db_types
        )
        if value is None and not typed:
            continue
        bindings.append((_text(target, content), None if typed else value))
    for assignment in _descendants(root, "assignment_expression"):
        target = assignment.child_by_field_name("left")
        if target is not None and target.type == "identifier":
            bindings.append(
                (_text(target, content), assignment.child_by_field_name("right"))
            )
    # Names bound to other handle names settle over a few passes; a name
    # with any binding that is not a handle is never one.
    handles = set()
    for _ in range(3):
        other = {
            name
            for name, value in bindings
            if value is not None and not _mongodb_handle(value, content, handles)
        }
        handles = {name for name, _ in bindings} - other
    return handles, other


def extract_mongodb_collections(tree, content, file, definitions, project=False):
    """``<db>.collection('name')`` calls of the MongoDB driver in a file that
    imports mongodb, mongoose or mongoskin (a ``typeof import('mongoose')``
    type counts), or of a package that depends on one (``project``). The
    receiver must be a database handle the file can see: ``x.db``,
    ``x.db(...)``, ``x.connection``, ``a || b`` of handles, or a name the
    file binds (declarations and assignments) only to handles or types as
    mongodb's ``Db``. A collection assigned to ``this.f`` takes the methods
    the file calls on ``this.f``. The method called on the collection,
    directly or through a ``const`` holding it in the same function, says
    whether it reads or writes."""
    root = tree.root_node
    if b".collection(" not in content:
        return []
    bindings = script_bindings(root, content)
    typed_import = any(
        f"import({q}{module}{q})".encode() in content
        for module in _MONGODB_MODULES
        for q in "'\""
    )
    if (
        not project
        and not typed_import
        and not any(source in _MONGODB_MODULES for source, _ in bindings.values())
    ):
        return []
    db_types = {
        local
        for local, (source, name) in bindings.items()
        if source == "mongodb" and name == "Db"
    }

    def handle(node):
        return _mongodb_handle(node, content)

    # Names bound to a database handle, and every other binding of a name.
    handles, other = _mongodb_handle_names(root, content, db_types)
    for kind in ("required_parameter", "optional_parameter"):
        for parameter in _descendants(root, kind):
            target = parameter.child_by_field_name("pattern")
            if target is None or target.type != "identifier":
                continue
            annotation = parameter.child_by_field_name("type")
            typed = (
                annotation is not None
                and _text(annotation, content).lstrip(": ") in db_types
            )
            (handles if typed else other).add(_text(target, content))
    for parameter in _descendants(root, "formal_parameters"):
        for target in parameter.named_children:
            if target.type == "identifier":
                other.add(_text(target, content))
    handles -= other

    def method_of(call):
        parent = call.parent
        if parent is None or parent.type != "member_expression":
            return None
        outer = parent.parent
        if outer is None or outer.type != "call_expression":
            return None
        return _text(parent.child_by_field_name("property"), content)

    found = []
    for call in _descendants(root, "call_expression"):
        function = call.child_by_field_name("function")
        if function is None or function.type != "member_expression":
            continue
        if _text(function.child_by_field_name("property"), content) != "collection":
            continue
        receiver = _unwrap(function.child_by_field_name("object"))
        named = (
            receiver is not None
            and receiver.type == "identifier"
            and _text(receiver, content) in handles
        )
        if not (handle(receiver) or named):
            continue
        arguments = call.child_by_field_name("arguments")
        args = arguments.named_children if arguments is not None else []
        if len(args) != 1:
            continue
        name = _script_string(args[0], content)
        if not name:
            continue
        methods = set()
        direct = method_of(call)
        if direct is not None:
            methods.add(direct)
        else:
            holder = call.parent
            while holder is not None and holder.type in (
                "await_expression",
                "parenthesized_expression",
                "as_expression",
                "non_null_expression",
            ):
                holder = holder.parent
            if holder is not None and holder.type == "variable_declarator":
                target = holder.child_by_field_name("name")
                scope_node = holder
                while scope_node.parent is not None and scope_node.type not in (
                    "function_declaration",
                    "function_expression",
                    "arrow_function",
                    "method_definition",
                    "program",
                ):
                    scope_node = scope_node.parent
                if target is not None and target.type == "identifier":
                    local = _text(target, content)
                    for use in _descendants(scope_node, "member_expression"):
                        obj = use.child_by_field_name("object")
                        if (
                            obj is not None
                            and obj.type == "identifier"
                            and _text(obj, content) == local
                            and use.parent is not None
                            and use.parent.type == "call_expression"
                            and use.parent.child_by_field_name("function") == use
                        ):
                            methods.add(
                                _text(use.child_by_field_name("property"), content)
                            )
                        elif obj is not None and _text(obj, content) == local:
                            methods.add(None)  # used some other way
                    if not methods:
                        methods.add(None)
            elif (
                holder is not None
                and holder.type == "assignment_expression"
                and holder.child_by_field_name("left") is not None
                and holder.child_by_field_name("left").type == "member_expression"
                and _text(
                    holder.child_by_field_name("left").child_by_field_name("object"),
                    content,
                )
                == "this"
            ):
                # this.f = db.collection('x'): the methods called on this.f
                # anywhere in the file.
                held = _text(holder.child_by_field_name("left"), content)
                for use in _descendants(root, "member_expression"):
                    obj = use.child_by_field_name("object")
                    if obj is None or _text(obj, content) != held:
                        continue
                    if (
                        use.parent is not None
                        and use.parent.type == "call_expression"
                        and use.parent.child_by_field_name("function") == use
                    ):
                        methods.add(_text(use.child_by_field_name("property"), content))
                    else:
                        methods.add(None)
                if not methods:
                    methods.add(None)
            else:
                methods.add(None)
        reads = any(m not in MONGODB_WRITES for m in methods)
        writes = any(m not in MONGODB_READS for m in methods)
        found.append(
            MongoCollectionUse(
                file,
                _innermost(definitions, file, call),
                name,
                reads,
                writes,
                call.start_point.row + 1,
                call.start_point.column,
            )
        )
    return found


# Knex query builder -----------------------------------------------------------
KNEX_MODULES = ("knex",)
# Builder methods whose first argument names a table.
KNEX_TABLE_METHODS = frozenset(
    "table from into join innerJoin leftJoin leftOuterJoin rightJoin "
    "rightOuterJoin fullOuterJoin crossJoin joinRaw".split()
) - {"joinRaw"}
# Builder methods that write to the query's table.
KNEX_WRITES = frozenset(
    "insert update del delete truncate increment decrement upsert merge".split()
)
# Builder methods that read rows, alongside a write on a held query.
KNEX_READS = frozenset(
    "select first pluck count countDistinct min max sum avg distinct".split()
)
KNEX_TYPES = ("Knex", "Knex.Transaction", "Transaction", "Knex.QueryBuilder")

# Objection.js: a class extending objection's Model (directly or through
# other classes) with a static tableName maps to that table, and
# ``X.query()`` starts a Knex query builder on it (objection's documented
# static API). Its own builder methods that write, and those that pick a
# row by the model's idColumn ("id" unless the class sets one).
OBJECTION_MODULES = ("objection",)
OBJECTION_SETS = {
    "patch": "update",
    "updateAndFetch": "update",
    "patchAndFetch": "update",
    "insertAndFetch": "insert",
    "patchAndFetchById": "update",
    "updateAndFetchById": "update",
    "deleteById": "delete",
}
OBJECTION_BY_ID = frozenset(
    {"findById", "patchAndFetchById", "updateAndFetchById", "deleteById"}
)
# Writes through relations whose columns the call does not fix.
OBJECTION_GRAPH_WRITES = frozenset(
    {
        "insertGraph",
        "upsertGraph",
        "insertGraphAndFetch",
        "upsertGraphAndFetch",
        "relate",
        "unrelate",
    }
)
OBJECTION_WRITES = frozenset(OBJECTION_SETS) | OBJECTION_GRAPH_WRITES
# Nodes that hold the names declared in them.
SCRIPT_SCOPES = frozenset(
    {
        "program",
        "function_declaration",
        "function_expression",
        "arrow_function",
        "method_definition",
        "class_body",
    }
)
# Builder methods that load relations named by a relation expression.
OBJECTION_EAGER = frozenset(
    {"withGraphFetched", "withGraphJoined", "eager", "joinEager", "fetchGraph"}
)


def objection_relation_paths(expression):
    """The relation paths an objection relation expression names:
    ``'[pets, children.[pets, movies]]'`` gives (pets), (children),
    (children, pets), (children, movies). Modifiers (``pets(onlyDogs)``)
    and aliases (``pets as dogs``) are dropped; recursion markers end a
    path."""
    tokens = re.findall(r"[A-Za-z_$][\w$]*|\(|\)|\[|\]|\.|,|\*|\^", expression)
    paths, position = [], 0

    def parse(prefix):
        nonlocal position
        if position < len(tokens) and tokens[position] == "[":
            position += 1
            while position < len(tokens) and tokens[position] != "]":
                if tokens[position] == ",":
                    position += 1
                    continue
                before = position
                parse(prefix)
                if position == before:
                    position += 1
            position += 1
            return
        if position >= len(tokens) or not re.match(r"[A-Za-z_$]", tokens[position]):
            position += 1
            return
        path = (*prefix, tokens[position])
        paths.append(path)
        position += 1
        if position < len(tokens) and tokens[position] == "(":
            depth = 0
            while position < len(tokens):
                depth += {"(": 1, ")": -1}.get(tokens[position], 0)
                position += 1
                if depth == 0:
                    break
        if position + 1 < len(tokens) and tokens[position] == "as":
            position += 2
        if position < len(tokens) and tokens[position] == ".":
            position += 1
            parse(path)

    while position < len(tokens):
        before = position
        parse(())
        if position == before:
            position += 1
    return list(dict.fromkeys(paths))


@dataclass(frozen=True)
class ObjectionClass:
    """A class of a script file that extends another: an objection model
    once its base resolves to objection's Model."""

    file: str
    class_id: str | None
    name: str
    # The base as written: (module, imported name) when imported, else
    # (None, local name); ("objection", "Model") for objection's own.
    base: tuple
    # The file's name for an imported base (None for one of the file).
    base_local: str | None
    table: str | None
    id_column: str | None
    exported_default: bool
    line: int
    column: int
    # (name, modelClass as written or None, table of join.to or None,
    # table of join.through.from or None) of each relationMappings entry.
    relations: tuple = ()


def _static_object(body, name, content):
    """The object literal a class body's static member ``name`` holds
    (``static name = {...}`` or a getter whose last statement returns
    one), or None."""
    for member in body.named_children if body is not None else []:
        if not any(_text(c, content) == "static" for c in member.children):
            continue
        key = member.child_by_field_name("name") or member.child_by_field_name(
            "property"
        )
        if key is None or _text(key, content) != name:
            continue
        if member.type == "method_definition":
            block = member.child_by_field_name("body")
            returns = [
                c
                for c in (block.named_children if block else [])
                if c.type == "return_statement"
            ]
            value = next(iter(returns[-1].named_children), None) if returns else None
        else:
            value = _unwrap(member.child_by_field_name("value"))
            if value is not None and value.type in (
                "arrow_function",
                "function_expression",
            ):
                # static name = () => ({...}), as objection accepts.
                body = value.child_by_field_name("body")
                if body is not None and body.type == "statement_block":
                    returns = [
                        c for c in body.named_children if c.type == "return_statement"
                    ]
                    body = (
                        next(iter(returns[-1].named_children), None)
                        if returns
                        else None
                    )
                value = body
        value = _unwrap(value)
        return value if value is not None and value.type == "object" else None
    return None


def _object_pairs(node, content):
    """{key: value node} of an object literal's plain pairs."""
    found = {}
    for pair in node.named_children if node is not None else []:
        if pair.type == "pair":
            key = _script_key(pair.child_by_field_name("key"), content)
            if key is not None:
                found[key] = _unwrap(pair.child_by_field_name("value"))
    return found


def _objection_relations(body, content):
    """The relationMappings entries of a model class body: (name, modelClass
    as written, table of join.to, table of join.through.from)."""
    found = []
    mappings = _static_object(body, "relationMappings", content)
    for name, value in _object_pairs(mappings, content).items():
        if value is None or value.type != "object":
            continue
        entry = _object_pairs(value, content)
        model = entry.get("modelClass")
        if model is not None and model.type == "arrow_function":
            model = _unwrap(model.child_by_field_name("body"))
        written = _text(model, content) if model is not None else None
        if model is not None and model.type not in ("identifier", "member_expression"):
            written = None
        join = _object_pairs(entry.get("join"), content)

        def table_of(node):
            text = _script_string(node, content)
            if not text or "." not in text:
                return None
            return text.rpartition(".")[0].rpartition(".")[2] or None

        through = _object_pairs(join.get("through"), content)
        found.append(
            (name, written, table_of(join.get("to")), table_of(through.get("from")))
        )
    return tuple(found)


def _static_string(body, name, content):
    """The string a class body's static member ``name`` holds: ``static
    name = 'x'`` or ``static get name() { return 'x' }``. None when absent
    or not a literal; False when set to something else."""
    for member in body.named_children if body is not None else []:
        if not any(_text(c, content) == "static" for c in member.children):
            continue
        key = member.child_by_field_name("name") or member.child_by_field_name(
            "property"
        )
        if key is None or _text(key, content) != name:
            continue
        if member.type == "method_definition":
            if not any(_text(c, content) == "get" for c in member.children):
                return False
            block = member.child_by_field_name("body")
            statements = [
                c
                for c in (block.named_children if block else [])
                if c.type != "comment"
            ]
            if len(statements) != 1 or statements[0].type != "return_statement":
                return False
            value = next(iter(statements[0].named_children), None)
        else:
            value = member.child_by_field_name("value")
        text = _script_string(_unwrap(value), content)
        return text if text else False
    return None


def extract_objection_classes(tree, content, file, definitions):
    """The classes of a script file that extend another class, with their
    static tableName and idColumn: candidates for objection models, which
    the caller resolves through their bases."""
    if b"extends" not in content:
        return []
    root = tree.root_node
    bindings = script_bindings(root, content)
    exported = set()
    for node in _descendants(root, "assignment_expression"):
        left = node.child_by_field_name("left")
        right = _unwrap(node.child_by_field_name("right"))
        if (
            left is not None
            and _text(left, content) == "module.exports"
            and right is not None
            and right.type == "identifier"
        ):
            exported.add(_text(right, content))
    for node in root.named_children:
        if node.type == "export_statement" and any(
            c.type == "default" or _text(c, content) == "default" for c in node.children
        ):
            value = node.child_by_field_name("value") or node.child_by_field_name(
                "declaration"
            )
            if value is not None and value.type == "identifier":
                exported.add(_text(value, content))
            elif value is not None and value.child_by_field_name("name") is not None:
                exported.add(_text(value.child_by_field_name("name"), content))
    found = []
    for node in [
        *_descendants(root, "class_declaration"),
        *_descendants(root, "abstract_class_declaration"),
        *_descendants(root, "class"),
    ]:
        name_node = node.child_by_field_name("name")
        base = _heritage(node)
        if name_node is None or base is None:
            continue
        if base.type == "identifier":
            written = _text(base, content)
            written_base = bindings.get(written, (None, written))
            base_local = written if written in bindings else None
        elif base.type == "member_expression":
            # objection.Model, or a member of an imported module.
            target = base.child_by_field_name("object")
            module = bindings.get(_text(target, content)) if target else None
            if module is None or module[1] not in ("default", "*"):
                continue
            written_base = (
                module[0],
                _text(base.child_by_field_name("property"), content),
            )
            base_local = None
        else:
            continue
        body = node.child_by_field_name("body")
        table = _static_string(body, "tableName", content)
        id_column = _static_string(body, "idColumn", content)
        name = _text(name_node, content)
        found.append(
            ObjectionClass(
                file,
                _innermost(definitions, file, name_node),
                name,
                written_base,
                base_local,
                table or None,
                "id" if id_column is None else (id_column or None),
                name in exported,
                name_node.start_point.row + 1,
                name_node.start_point.column,
                _objection_relations(body, content),
            )
        )
    return found


# MikroORM: classes decorated @Entity (from a @mikro-orm package) map to
# tableName (or collection), else the naming strategy's classToTableName:
# UnderscoreNamingStrategy for SQL drivers, MongoNamingStrategy for
# @mikro-orm/mongodb (naming-strategy/*.js of @mikro-orm/core 6).
MIKRO_ORM_SCOPE = "@mikro-orm/"
MIKRO_ORM_MONGO = "@mikro-orm/mongodb"
# The packages an app using MikroORM depends on: the core and its drivers.
MIKRO_ORM_PACKAGES = (
    "@mikro-orm/core",
    MIKRO_ORM_MONGO,
    "@mikro-orm/postgresql",
    "@mikro-orm/mysql",
    "@mikro-orm/mariadb",
    "@mikro-orm/sqlite",
    "@mikro-orm/better-sqlite",
    "@mikro-orm/libsql",
    "@mikro-orm/mssql",
    "@mikro-orm/nestjs",
)
# EntityManager and EntityRepository methods that read, and that write.
MIKRO_ORM_READS = frozenset(
    "find findOne findOneOrFail findAll findAndCount findByCursor count "
    "populate stream".split()
)
MIKRO_ORM_WRITES = frozenset(
    "create insert insertMany nativeInsert nativeUpdate nativeDelete upsert "
    "upsertMany".split()
)
# Methods that persist or remove an entity instance passed to them.
MIKRO_ORM_PERSISTS = frozenset("persist persistAndFlush remove removeAndFlush".split())
# Property decorators that hold a column, and relation decorators that
# hold a join column (ManyToOne, an owning OneToOne).
MIKRO_ORM_COLUMNS = frozenset(
    {"Property", "PrimaryKey", "SerializedPrimaryKey", "Enum"}
)
MIKRO_ORM_JOINS = frozenset({"ManyToOne", "OneToOne"})
MIKRO_ORM_REPOSITORIES = frozenset({"EntityRepository", "SqlEntityRepository"})


def mikro_orm_table_name(name, mongo):
    """classToTableName of MikroORM's default naming strategy."""
    if mongo:
        return re.sub(r"([a-z])([A-Z])", r"\1-\2", name).lower()
    return re.sub(r"([a-z])([A-Z])", r"\1_\2", name).lower()


def mikro_orm_column_name(name, mongo, join=False):
    """propertyToColumnName (joinColumnName for a join) of MikroORM's
    default naming strategy."""
    if mongo:
        return name
    column = re.sub(r"([a-z])([A-Z])", r"\1_\2", name).lower()
    return column + "_id" if join else column


@dataclass(frozen=True)
class MikroEntity:
    file: str
    class_id: str | None
    name: str
    entity: bool  # decorated @Entity (not abstract)
    base: str | None  # the class it extends, as written
    table: str | None  # tableName or collection
    # (property, column or None for the default, join) of each column.
    columns: tuple
    # A repository class for EntityRepository<X>: X.
    repository_of: str | None
    line: int
    column: int


@dataclass(frozen=True)
class MikroAccess:
    file: str
    caller_id: str | None
    entity: str  # entity class name as written
    reads: bool
    writes: bool
    line: int
    column: int
    keys: tuple = ()  # (property, sets)


def _decorators(node):
    """The decorators of a class (also on its export statement) or member."""
    found = [c for c in node.children if c.type == "decorator"]
    if node.parent is not None and node.parent.type == "export_statement":
        found += [c for c in node.parent.children if c.type == "decorator"]
    return found


def _decorator_call(decorator, content):
    """(name, argument nodes) of ``@Name(...)`` or ``@Name``."""
    call = decorator.named_children[0] if decorator.named_children else None
    if call is not None and call.type == "identifier":
        return _text(call, content), []
    if call is None or call.type != "call_expression":
        return None, []
    function = call.child_by_field_name("function")
    arguments = call.child_by_field_name("arguments")
    return (
        _text(function, content) if function is not None else None,
        [
            c
            for c in (arguments.named_children if arguments else [])
            if c.type != "comment"
        ],
    )


def extract_mikro_orm(tree, content, file, definitions, project=False):
    """(classes, accesses) of one TypeScript or JavaScript file: entity
    classes (and classes they extend, and repository classes) with their
    columns, and the EntityManager and repository calls made on entities.
    Names are resolved by the caller. Calls are read in a file importing
    a @mikro-orm package or below a package.json depending on one
    (``project``)."""
    root = tree.root_node
    bindings = script_bindings(root, content)
    mikro = {
        local: name
        for local, (source, name) in bindings.items()
        if source.startswith(MIKRO_ORM_SCOPE)
    }
    classes = []
    for node in [
        *_descendants(root, "class_declaration"),
        *_descendants(root, "abstract_class_declaration"),
    ]:
        name_node = node.child_by_field_name("name")
        if name_node is None:
            continue
        entity, table = False, None
        for decorator in _decorators(node):
            called, args = _decorator_call(decorator, content)
            if called is None or mikro.get(called) != "Entity":
                continue
            options = _object_pairs(args[0], content) if args else {}
            abstract = options.get("abstract")
            entity = not (abstract is not None and _text(abstract, content) == "true")
            table = _script_string(options.get("tableName"), content) or _script_string(
                options.get("collection"), content
            )
        base = _heritage(node)
        base_name = repository_of = None
        if base is not None:
            written = _text(base, content)
            if base.parent is not None and base.parent.type == "extends_clause":
                # With its type arguments: EntityRepository<User>.
                written = re.sub(
                    r"^extends\s+", "", _text(base.parent, content)
                ).strip()
            if base.type == "identifier" and "<" not in written:
                base_name = written
            else:
                match = re.fullmatch(r"([\w$]+)\s*<\s*([\w$]+)\s*(?:,[^>]*)?>", written)
                if match and mikro.get(match.group(1)) in MIKRO_ORM_REPOSITORIES:
                    repository_of = match.group(2)
                elif match:
                    base_name = match.group(1)
        columns = []
        body = node.child_by_field_name("body")
        for member in body.named_children if body is not None else ():
            if member.type != "public_field_definition":
                continue
            key = member.child_by_field_name("name")
            if key is None or key.type != "property_identifier":
                continue
            for decorator in _decorators(member):
                called, args = _decorator_call(decorator, content)
                kind = mikro.get(called)
                if kind not in MIKRO_ORM_COLUMNS | MIKRO_ORM_JOINS:
                    continue
                options = next(
                    (_object_pairs(a, content) for a in args if a.type == "object"),
                    {},
                )
                owner = options.get("owner")
                if (
                    kind == "OneToOne"
                    and (owner is None or _text(owner, content) != "true")
                    and not any(_text(a, content) == "true" for a in args)
                ):
                    # Not the owning side: its column is on the other table.
                    continue
                field_name = _script_string(options.get("fieldName"), content)
                columns.append(
                    (_text(key, content), field_name, kind in MIKRO_ORM_JOINS)
                )
                break
        if not (entity or columns or repository_of or table):
            continue
        classes.append(
            MikroEntity(
                file,
                _innermost(definitions, file, name_node),
                _text(name_node, content),
                entity,
                base_name,
                table,
                tuple(columns),
                repository_of,
                name_node.start_point.row + 1,
                name_node.start_point.column,
            )
        )

    # Names that hold a repository of an entity (typed EntityRepository<X>
    # or a repository class, decorated @InjectRepository(X), or assigned
    # em.getRepository(X)), and names holding an entity instance.
    repositories, instances = {}, defaultdict(set)

    def scope_of(node):
        # The tree's root when nothing encloses the node: a file that does
        # not parse has an ERROR root rather than a program.
        scope = node
        while scope.parent is not None:
            scope = scope.parent
            if scope.type in SCRIPT_SCOPES:
                break
        return scope

    for kind, name_field in (
        ("required_parameter", "pattern"),
        ("optional_parameter", "pattern"),
        ("public_field_definition", "name"),
        ("variable_declarator", "name"),
    ):
        for node in _descendants(root, kind):
            target = node.child_by_field_name(name_field)
            if target is None or target.type not in (
                "identifier",
                "property_identifier",
            ):
                continue
            name = _text(target, content)
            annotation = node.child_by_field_name("type")
            written = (
                _text(annotation, content).lstrip(": ").strip() if annotation else ""
            )
            match = re.fullmatch(r"([\w$]+)\s*<\s*([\w$]+)\s*>", written)
            for decorator in _decorators(node):
                called, args = _decorator_call(decorator, content)
                if mikro.get(called) == "InjectRepository" and args:
                    repositories[name] = ("entity", _text(args[0], content))
            if match and mikro.get(match.group(1)) in MIKRO_ORM_REPOSITORIES:
                repositories.setdefault(name, ("entity", match.group(2)))
            elif re.fullmatch(r"[\w$]+", written):
                # A repository class of the project, or an entity.
                repositories.setdefault(name, ("class", written))
                if kind != "public_field_definition":
                    instances[scope_of(node).id, name].add(written)
            value = _unwrap(node.child_by_field_name("value"))
            if kind == "variable_declarator" and value is not None:
                if value.type == "new_expression":
                    constructor = value.child_by_field_name("constructor")
                    instances[scope_of(node).id, name].add(_text(constructor, content))
                elif value.type == "call_expression":
                    function = value.child_by_field_name("function")
                    method = (
                        _text(function.child_by_field_name("property"), content)
                        if function is not None and function.type == "member_expression"
                        else None
                    )
                    arguments = value.child_by_field_name("arguments")
                    first = (
                        next(iter(arguments.named_children), None)
                        if arguments
                        else None
                    )
                    if method == "getRepository" and first is not None:
                        repositories[name] = ("entity", _text(first, content))
                    elif method in ("create", "findOne", "findOneOrFail"):
                        # Through a repository, its entity; else the entity
                        # an EntityManager call names first.
                        instances[scope_of(node).id, name].add(
                            (
                                "call",
                                function.child_by_field_name("object"),
                                (
                                    _text(first, content)
                                    if first is not None and first.type == "identifier"
                                    else None
                                ),
                            )
                        )

    def instance_entity(node):
        """The class an identifier's declaration gives it, or None."""
        if node is None or node.type != "identifier":
            return None
        written = _text(node, content)
        scope = node.parent
        while scope is not None:
            if scope.type in SCRIPT_SCOPES and (scope.id, written) in instances:
                found = set()
                for entry in instances[scope.id, written]:
                    if isinstance(entry, tuple):
                        held = repository(_unwrap(entry[1]))
                        if held is not None:
                            entry = (
                                held[1]
                                if held[0] == "entity"
                                else ("repository", held[1])
                            )
                        else:
                            entry = entry[2]
                    found.add(entry)
                return next(iter(found)) if len(found) == 1 else None
            scope = scope.parent
        return None

    def repository(receiver):
        """("entity" | "class", name) of a receiver holding a repository."""
        if receiver is None:
            return None
        if receiver.type == "member_expression":
            return repositories.get(
                _text(receiver.child_by_field_name("property"), content)
            )
        if receiver.type == "identifier":
            return repositories.get(_text(receiver, content))
        return None

    def keys_of(node, sets):
        if node is None or node.type != "object":
            return []
        return [(key, sets) for key in _object_pairs(node, content)] + [
            (_text(c, content), sets)
            for c in node.named_children
            if c.type == "shorthand_property_identifier"
        ]

    accesses = []
    if not mikro and not project:
        return classes, accesses
    for call in _descendants(root, "call_expression"):
        function = _unwrap(call.child_by_field_name("function"))
        if function is None or function.type != "member_expression":
            continue
        method = _text(function.child_by_field_name("property"), content)
        known = MIKRO_ORM_READS | MIKRO_ORM_WRITES | MIKRO_ORM_PERSISTS
        if method not in known:
            continue
        receiver = _unwrap(function.child_by_field_name("object"))
        arguments = call.child_by_field_name("arguments")
        args = [
            c
            for c in (arguments.named_children if arguments else [])
            if c.type != "comment"
        ]
        held = repository(receiver)
        if held is not None and held[0] == "class" and held[1] in mikro:
            # Typed as one of MikroORM's own classes (an EntityManager).
            held = None
        entity, rest = None, args
        if method in MIKRO_ORM_PERSISTS:
            first = args[0] if args else None
            entity, rest = instance_entity(first), []
            if entity is None:
                continue
        elif held is not None and held[0] == "entity":
            entity = held[1]
        elif held is not None:
            entity = ("repository", held[1])
        elif args and args[0].type in ("identifier", "member_expression"):
            # EntityManager calls name the entity first.
            entity, rest = _text(args[0], content), args[1:]
        if entity is None:
            continue
        writes = method in MIKRO_ORM_WRITES or method in MIKRO_ORM_PERSISTS
        keys = []
        if method in ("nativeUpdate",):
            keys = keys_of(rest[0] if rest else None, False) + keys_of(
                rest[1] if len(rest) > 1 else None, True
            )
        elif method in MIKRO_ORM_WRITES:
            keys = keys_of(rest[0] if rest else None, True)
        elif method in MIKRO_ORM_READS and method != "count":
            keys = keys_of(rest[0] if rest else None, False)
        where = function.child_by_field_name("property")
        accesses.append(
            MikroAccess(
                file,
                _innermost(definitions, file, call),
                entity,
                not writes,
                writes,
                where.start_point.row + 1,
                where.start_point.column,
                tuple(dict.fromkeys(keys)),
            )
        )
    return classes, accesses


# ent (entgo.io): the code ent generates for each schema type holds the
# type's table and columns as constants of a package named after the type
# (``package user``: ``Table = "users"``, ``FieldName = "name"``), and the
# query, create, update and delete builders as types of the package above
# it (``UserQuery``, ``UserCreate``, ...). Builder methods that run the
# statement, by what the builder does.
ENT_GENERATED = re.compile(rb"^// Code generated by entc?, DO NOT EDIT\.", re.MULTILINE)
ENT_READ_BUILDERS = ("Client", "Query", "Select", "GroupBy")
ENT_WRITE_BUILDERS = (
    "Create",
    "CreateBulk",
    "Update",
    "UpdateOne",
    "Delete",
    "DeleteOne",
)
ENT_RUNS = frozenset(
    "Only OnlyX OnlyID OnlyIDX First FirstX FirstID FirstIDX All AllX IDs "
    "IDsX Count CountX Exist ExistX Scan ScanX Strings StringsX Ints IntsX "
    "Get GetX Save SaveX Exec ExecX".split()
)
# Predicate function suffixes ent generates per field (user.NameEQ).
ENT_PREDICATES = (
    "EqualFold",
    "ContainsFold",
    "HasPrefix",
    "HasSuffix",
    "Contains",
    "NotNil",
    "IsNil",
    "NotIn",
    "NEQ",
    "GTE",
    "LTE",
    "EQ",
    "GT",
    "LT",
    "In",
)


@dataclass(frozen=True)
class EntType:
    """A schema type's generated package: its directory, table and
    {Go field name: column} (FieldCurrentTimes = "current_times" gives
    CurrentTimes)."""

    directory: str
    table: str
    fields: tuple  # ((Go name, column), ...)
    line: int


def extract_ent_type(tree, content, file):
    """The EntType a generated ent file declares (``Table`` and ``Field*``
    string constants in a file ent generated), or None."""
    if not ENT_GENERATED.search(content[:400]) or b"Table" not in content:
        return None
    table, fields, line = None, [], 0
    for spec in _descendants(tree.root_node, "const_spec"):
        names = [c for c in spec.children_by_field_name("name")]
        value = spec.child_by_field_name("value")
        if len(names) != 1 or value is None or len(value.named_children) != 1:
            continue
        literal = value.named_children[0]
        if literal.type != "interpreted_string_literal":
            continue
        text = _text(literal, content)[1:-1]
        name = _text(names[0], content)
        if name == "Table":
            table, line = text, spec.start_point.row + 1
        elif name.startswith("Field") and len(name) > 5:
            fields.append((name[5:], text))
    if not table:
        return None
    return EntType(posixpath.dirname(file), table, tuple(fields), line)


def extract_ent_predicates(tree, content, file, definitions, packages):
    """(caller id, package path, Go field name, line, column) of each call
    of a generated field predicate (``user.NameEQ(...)``) of an ent type
    package a file imports; ``packages`` is {import path: EntType}."""
    imports = {}
    for spec in _descendants(tree.root_node, "import_spec"):
        path = spec.child_by_field_name("path")
        if path is None:
            continue
        text = _text(path, content).strip('"`')
        if text not in packages:
            continue
        alias = spec.child_by_field_name("name")
        local = _text(alias, content) if alias is not None else text.rpartition("/")[2]
        imports[local] = text
    found = []
    if not imports:
        return found
    for call in _descendants(tree.root_node, "call_expression"):
        function = call.child_by_field_name("function")
        if function is None or function.type != "selector_expression":
            continue
        operand = function.child_by_field_name("operand")
        field = function.child_by_field_name("field")
        path = imports.get(_text(operand, content)) if operand is not None else None
        if path is None or field is None:
            continue
        name = _text(field, content)
        known = dict(packages[path].fields)
        for suffix in ENT_PREDICATES:
            if name.endswith(suffix) and name[: -len(suffix)] in known:
                found.append(
                    (
                        _innermost(definitions, file, call),
                        path,
                        name[: -len(suffix)],
                        field.start_point.row + 1,
                        field.start_point.column,
                    )
                )
                break
    return found


# bun (github.com/uptrace/bun): a struct embedding bun.BaseModel maps to
# the table its tag names (``bun:"table:users"`` or ``bun:"users"``), and
# its fields to columns (the tag's name, else bun's internal.Underscore of
# the Go name). Query builders run on the model passed to Model() or the
# table passed to Table(), by the builder's kind.
BUN_MODULE = "github.com/uptrace/bun"
# bun.BaseModel is an alias of schema.BaseModel.
BUN_SCHEMA = BUN_MODULE + "/schema"
BUN_QUERIES = {
    "SelectQuery": False,
    "InsertQuery": True,
    "UpdateQuery": True,
    "DeleteQuery": True,
    "MergeQuery": True,
}


def bun_underscore(name):
    """bun's internal.Underscore: "CamelCasedString" to
    "camel_cased_string" (an upper case letter after or before a lower case
    one starts a word)."""
    found = []
    for i, c in enumerate(name):
        if c.isascii() and c.isupper():
            if (
                i > 0
                and i + 1 < len(name)
                and (name[i - 1].islower() or name[i + 1].islower())
            ):
                found.append("_")
            found.append(c.lower())
        else:
            found.append(c)
    return "".join(found)


def bun_tag(tag):
    """(name, {option: value}) of a struct tag's bun key, or None."""
    match = re.search(r'(?:^|\s)bun:"([^"]*)"', tag or "")
    if match is None:
        return None
    parts = match.group(1).split(",")
    options = {}
    for part in parts[1:]:
        key, _, value = part.partition(":")
        options[key.strip()] = value.strip()
    name, _, value = parts[0].partition(":")
    if value:
        # table:users as the first item is an option, not a name.
        options[name.strip()] = value.strip()
        name = ""
    return name.strip(), options


def bun_model(model):
    """(table, [(field, column, line)]) of a gofacts model embedding
    bun.BaseModel whose tag names its table, or None."""
    base = next(
        (
            f
            for f in model.fields
            if f.embedded
            and f.type in ((BUN_MODULE, "BaseModel"), (BUN_SCHEMA, "BaseModel"))
        ),
        None,
    )
    if base is None:
        return None
    tag = bun_tag(base.tag) or ("", {})
    table = tag[1].get("table") or tag[0]
    if not table:
        return None
    table = table.rpartition(".")[2]
    columns = []
    for f in model.fields:
        if f.embedded or not f.name[:1].isupper():
            continue
        name, options = bun_tag(f.tag) or ("", {})
        if name == "-" or "rel" in options or "m2m" in options:
            continue
        column = options.get("column") or name or bun_underscore(f.name)
        columns.append((f.name, column, f.line))
    return table, columns


# beego's ORM (github.com/beego/beego/v2/client/orm, and astaxie/beego/orm
# before it).
BEEGO_ORM_MODULES = (
    "github.com/astaxie/beego/orm",
    "github.com/astaxie/beego/client/orm",
    "github.com/beego/beego/client/orm",
    "github.com/beego/beego/v2/client/orm",
)
# Ormer methods passed a model (or, QueryTable, a table name) and whether
# they read, write or both.
BEEGO_MODEL_CALLS = {
    "QueryTable": (True, False),
    "Read": (True, False),
    "ReadForUpdate": (True, False),
    "LoadRelated": (True, False),
    "QueryM2M": (True, False),
    "ReadOrCreate": (True, True),
    "Insert": (False, True),
    "InsertOrUpdate": (False, True),
    "InsertMulti": (False, True),
    "Update": (False, True),
    "Delete": (False, True),
}
# QuerySeter methods taking column expressions, and those that write the
# chain's table.
BEEGO_COLUMN_READS = {
    "Filter",
    "Exclude",
    "OrderBy",
    "GroupBy",
    "Distinct",
    "Values",
    "ValuesList",
    "ValuesFlat",
}
BEEGO_SET_WRITES = {"Update", "Delete"}


def beego_snake(name):
    """beego's snakeString: an underscore before each capital letter after
    the first character that is not an underscore, then lower case
    (UserID is user_i_d)."""
    out, seen = [], False
    for i, ch in enumerate(name):
        if i > 0 and "A" <= ch <= "Z" and seen:
            out.append("_")
        if ch != "_":
            seen = True
        out.append(ch)
    return "".join(out).lower()


def beego_tag(tag):
    """{option: value} of a struct tag's orm key (``column(name);size(50)``
    gives {"column": "name", "size": "50"}), or None without one."""
    match = re.search(r'(?:^|\s)orm:"([^"]*)"', tag or "")
    if match is None:
        return None
    options = {}
    for part in match.group(1).split(";"):
        part = part.strip()
        name, _, value = part.partition("(")
        options[name.strip()] = value.rstrip(")").strip() if value else ""
    return options


def beego_columns(model, defaults=True):
    """[(field, column, line)] of a gofacts model as beego's getColumnName
    names them: the tag's column option, else snakeString of the field name
    (``_id`` added for rel(fk) and rel(one)); ignored fields, unexported and
    embedded ones and many-sided relations have none. ``defaults`` False
    (a configured name strategy) keeps only tagged names."""
    columns = []
    for f in model.fields:
        if f.embedded or not f.name[:1].isupper():
            continue
        options = beego_tag(f.tag) or {}
        if "-" in options or "reverse" in options:
            continue
        relation = options.get("rel")
        if relation == "m2m":
            continue
        column = options.get("column")
        if not column:
            if not defaults:
                continue
            column = beego_snake(f.name)
            if relation in ("fk", "one"):
                column += "_id"
        columns.append((f.name, column, f.line))
    return columns


def beego_column_expression(text):
    """The column a QuerySeter expression starts with (``user_id__in``,
    ``-created`` give user_id and created), or None."""
    text = (text or "").strip().lstrip("-")
    name = text.split("__", 1)[0]
    return name if re.fullmatch(r"[A-Za-z_]\w*", name or "") else None


def go_held_values(calls, returns, held_calls=()):
    """A function giving each gofacts reference the root of the references
    that hold one value as the code passes it on: a call's result (its own
    reference) and the variable it is assigned to; the operand of a call
    that continues it (a method whose receiver's type is its result's,
    ``qs = qs.Filter(...)``); and a call of a module function with what the
    function returns (a variable or a call, ``facts.returns``), on a
    receiver or by name (``facts.held_calls``)."""
    parent = {}

    def find(x):
        while parent.setdefault(x, x) != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    returned = defaultdict(list)
    for function, value in returns:
        if function is not None and value is not None:
            returned[function].append(value)
    for call in calls:
        if call.reference is None:
            continue
        refs = [call.assigned]
        result = call.result_types[0] if call.result_types else None
        receiver = (
            (call.receiver[0], call.receiver[1].lstrip("*")) if call.receiver else None
        )
        if result is not None and tuple(result) == receiver:
            refs.append(call.operand)
        refs.extend(returned.get(call.callee, ()))
        for ref in refs:
            if ref is not None:
                parent[find(ref)] = find(call.reference)
    for reference, callee, assigned in held_calls:
        if reference is None:
            continue
        for ref in (assigned, *returned.get(callee, ())):
            if ref is not None:
                parent[find(ref)] = find(reference)
    return find


def extract_beego_registrations(tree, content, file):
    """(prefix, suffix, argument line, 0-based column, [(import path, or
    None for the file's own package, type name)]) of each RegisterModel,
    RegisterModelWithPrefix or RegisterModelWithSuffix call of a beego ORM
    package a file imports; the prefix or suffix is the literal written, else
    None (a constant: read where it is passed)."""
    root = tree.root_node
    imports = _go_import_names(root, content)
    names = {name for name, path in imports.items() if path in BEEGO_ORM_MODULES}
    if not names:
        return []
    found = []
    for call in _descendants(root, "call_expression"):
        function = call.child_by_field_name("function")
        if function is None or function.type != "selector_expression":
            continue
        operand = function.child_by_field_name("operand")
        method = _text(function.child_by_field_name("field"), content)
        if (
            operand is None
            or _text(operand, content) not in names
            or method
            not in (
                "RegisterModel",
                "RegisterModelWithPrefix",
                "RegisterModelWithSuffix",
            )
        ):
            continue
        arguments = call.child_by_field_name("arguments")
        values = list(arguments.named_children) if arguments else []
        plain = method == "RegisterModel"
        if len(values) < (1 if plain else 2):
            continue
        text = "" if plain else _go_string(values[0], content)
        models = []
        for value in values[0 if plain else 1 :]:
            if value.type == "unary_expression":
                value = value.named_children[-1] if value.named_children else value
            if value.type == "composite_literal":
                written = value.child_by_field_name("type")
            elif (
                value.type == "call_expression"
                and _text(value.child_by_field_name("function"), content) == "new"
            ):
                inner = value.child_by_field_name("arguments")
                written = (
                    inner.named_children[0] if inner and inner.named_children else None
                )
            else:
                continue
            if written is None:
                continue
            if written.type == "qualified_type":
                package = imports.get(
                    _text(written.child_by_field_name("package"), content)
                )
                name = _text(written.child_by_field_name("name"), content)
                if package:
                    models.append((package, name))
            elif written.type == "type_identifier":
                models.append((None, _text(written, content)))
        prefix = method == "RegisterModelWithPrefix"
        found.append(
            (
                text if prefix else "",
                "" if prefix else text,
                values[0].start_point.row + 1,
                values[0].start_point.column,
                models,
            )
        )
    return found


@dataclass(frozen=True)
class KnexUse:
    """A table a Knex query names, or a ``createTable`` that declares one."""

    file: str
    caller_id: str | None
    table: str
    reads: bool
    writes: bool
    declares: bool
    line: int
    column: int
    # The statements the query runs written out as SQL for their columns
    # (``_knex_statement``): none when its clauses do not fix them.
    texts: tuple = ()
    # Started by an objection model's query().
    objection: bool = False


# Knex clauses that name the columns a query returns, the columns it picks
# rows by (or orders and groups them by), and the columns a write sets.
KNEX_COLUMNS = frozenset(
    {
        "select",
        "first",
        "pluck",
        "column",
        "distinct",
        "returning",
    }
)
KNEX_CONDITIONS = frozenset(
    {
        "where",
        "andWhere",
        "orWhere",
        "whereNot",
        "andWhereNot",
        "orWhereNot",
        "whereIn",
        "orWhereIn",
        "whereNotIn",
        "orWhereNotIn",
        "whereNull",
        "orWhereNull",
        "whereNotNull",
        "orWhereNotNull",
        "whereBetween",
        "orWhereBetween",
        "whereNotBetween",
        "orWhereNotBetween",
        "whereLike",
        "orWhereLike",
        "whereILike",
        "orWhereILike",
        "having",
        "orderBy",
        "groupBy",
    }
)
KNEX_SETS = frozenset(
    {
        "insert",
        "update",
        "upsert",
        "increment",
        "decrement",
    }
)


def _knex_names(node, content, keys=False):
    """The column names an argument fixes: a string literal (``'a'``,
    ``'t.a as b'``), an array of them, or (``keys``) the keys of an object
    literal or of each object of an array of them; None when the code
    does not fix them."""
    node = _unwrap(node)
    if node is None:
        return None
    if node.type == "array":
        found = []
        for element in node.named_children:
            names = _knex_names(element, content, keys)
            if names is None:
                return None
            found.extend(names)
        return found
    if keys:
        if node.type != "object":
            return None
        found = []
        for pair in node.named_children:
            if pair.type == "shorthand_property_identifier":
                found.append(_text(pair, content))
                continue
            name = _script_key(pair.child_by_field_name("key"), content)
            if pair.type != "pair" or not name:
                return None  # A spread or a computed key.
            found.append(name)
        return found
    text = _script_string(node, content)
    if text is None:
        return None
    # "t.a as b": the column; "*" or an expression is no column.
    name = re.split(r"\s+as\s+", text.strip(), maxsplit=1, flags=re.IGNORECASE)[0]
    name = name.strip()
    if not re.fullmatch(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)?", name):
        return None
    return [name]


# Objection's knexSnakeCaseMappers: knex config (wrapIdentifier and
# postProcessResponse) that writes every identifier the code names in
# camelCase as snake_case. Its options, as objection documents them.
KNEX_MAPPER_MODULE = "objection"
KNEX_MAPPER_OPTIONS = (
    "upperCase",
    "underscoreBeforeDigits",
    "underscoreBetweenUppercaseLetters",
    "noDoubleUnderscores",
)


def objection_snake_case(text, options=()):
    """objection 3's snakeCase (lib/utils/identifierMapping.js), which
    knexSnakeCaseMappers applies to each identifier; ``options`` holds the
    names of the options set true. Kysely's CamelCasePlugin uses a copy of
    it (createSnakeCaseMapper, kysely 0.29) that differs only before
    digits: ``noDoubleUnderscoresBeforeDigits``."""
    if not text:
        return text
    upper, lower = text.upper(), text.lower()
    if len(upper) != len(text) or len(lower) != len(text):
        return text  # Case changes the length: left as written.
    out = lower[0]
    for i in range(1, len(text)):
        char, prev = text[i], text[i - 1]
        insert = "noDoubleUnderscores" not in options or prev != "_"
        if (
            "underscoreBeforeDigits" in options
            and char.isdigit()
            and not prev.isdigit()
        ):
            # Kysely's copy of the function never doubles an underscore
            # before a digit (``noDoubleUnderscoresBeforeDigits``).
            if "noDoubleUnderscoresBeforeDigits" in options and prev == "_":
                insert = False
            out += "_" + char if insert else char
            continue
        if char == upper[i] and upper[i] != lower[i]:
            prev_upper = prev == upper[i - 1] and upper[i - 1] != lower[i - 1]
            if insert and (
                "underscoreBetweenUppercaseLetters" in options or not prev_upper
            ):
                out += "_" + lower[i]
            else:
                out += lower[i]
        else:
            out += char
    return out.upper() if "upperCase" in options else out


def knex_identifier_mapper(tree, content):
    """The options (a frozenset of the true ones) of the knexSnakeCaseMappers
    a file calls, imported from objection, or None when it calls none or
    passes options the code does not fix."""
    if b"knexSnakeCaseMappers" not in content:
        return None
    bindings = script_bindings(tree.root_node, content)
    local = {
        name
        for name, (module, imported) in bindings.items()
        if module == KNEX_MAPPER_MODULE and imported == "knexSnakeCaseMappers"
    }
    found = None
    for call in _descendants(tree.root_node, "call_expression"):
        function = _unwrap(call.child_by_field_name("function"))
        if function is None:
            continue
        if function.type == "identifier":
            named = _text(function, content) in local
        elif function.type == "member_expression":
            obj = function.child_by_field_name("object")
            named = (
                _text(function.child_by_field_name("property"), content)
                == "knexSnakeCaseMappers"
                and obj is not None
                and bindings.get(_text(obj, content), ("", ""))[0] == KNEX_MAPPER_MODULE
            )
        else:
            named = False
        if not named:
            continue
        arguments = call.child_by_field_name("arguments")
        args = [c for c in arguments.named_children if c.type != "comment"]
        options = set()
        if args:
            if args[0].type != "object":
                return None
            for pair in args[0].named_children:
                key = _script_key(pair.child_by_field_name("key"), content)
                value = pair.child_by_field_name("value")
                if (
                    pair.type != "pair"
                    or key not in KNEX_MAPPER_OPTIONS
                    or value is None
                    or value.type not in ("true", "false")
                ):
                    if key in ("preserveJsonKeys",) and pair.type == "pair":
                        continue
                    return None
                if value.type == "true":
                    options.add(key)
        if found is not None and found != frozenset(options):
            return None  # Two configurations: which one runs is not fixed.
        found = frozenset(options)
    return found


# Kysely's CamelCasePlugin and the options its constructor takes.
KYSELY_MAPPER_OPTIONS = (
    "upperCase",
    "underscoreBeforeDigits",
    "underscoreBetweenUppercaseLetters",
)


def kysely_identifier_mapper(tree, content):
    """The snake_case options (a frozenset, as objection_snake_case takes
    them) of the CamelCasePlugin a file constructs, imported from kysely,
    or None when it makes none or passes options the code does not fix."""
    if b"CamelCasePlugin" not in content:
        return None
    bindings = script_bindings(tree.root_node, content)
    local = {
        name
        for name, (module, imported) in bindings.items()
        if module == KYSELY_MODULE and imported == "CamelCasePlugin"
    }
    found = None
    for node in _descendants(tree.root_node, "new_expression"):
        constructor = node.child_by_field_name("constructor")
        if constructor is None or _text(constructor, content) not in local:
            continue
        arguments = node.child_by_field_name("arguments")
        args = [
            c
            for c in (arguments.named_children if arguments is not None else [])
            if c.type != "comment"
        ]
        options = {"noDoubleUnderscoresBeforeDigits"}
        if args:
            if args[0].type != "object":
                return None
            for pair in args[0].named_children:
                key = _script_key(pair.child_by_field_name("key"), content)
                value = pair.child_by_field_name("value")
                if pair.type == "pair" and key == "maintainNestedObjectKeys":
                    continue  # Result objects only.
                if (
                    pair.type != "pair"
                    or key not in KYSELY_MAPPER_OPTIONS
                    or value is None
                    or value.type not in ("true", "false")
                ):
                    return None
                if value.type == "true":
                    options.add(key)
        if found is not None and found != frozenset(options):
            return None
        found = frozenset(options)
    return found


def _knex_mapped(text, mapper):
    """``text`` (an identifier, ``t.c`` or ``t AS a``) with each name part
    mapped by ``mapper`` (objection_snake_case options), as the configured
    wrapIdentifier writes it."""
    if mapper is None:
        return text
    return re.sub(
        r"(?<![\w\x00])[A-Za-z_]\w*",
        lambda m: (
            m.group()
            if m.group().upper() in ("AS", "ON", "AND")
            else objection_snake_case(m.group(), mapper)
        ),
        text,
    )

def _knex_table_sql(text):
    """``t`` or ``t AS a`` of a Knex table argument (``'schema.t as a'``),
    or None when it is no plain name."""
    match = re.fullmatch(
        r"\s*(?:[A-Za-z_]\w*\.)?([A-Za-z_]\w*)(?:\s+as\s+([A-Za-z_]\w*))?\s*",
        text,
        re.IGNORECASE,
    )
    if match is None:
        return None
    return match.group(1) + (f" AS {match.group(2)}" if match.group(2) else "")


def _knex_join(method, args, content, mapper=None):
    """`` JOIN t AS a ON x = y`` of a Knex join call: its table, then two
    columns (with an operator between them, or not), or an object of
    columns joined to columns; None when the code does not fix them (a
    callback, a raw expression)."""
    table = (
        _knex_table_sql(_script_string(_unwrap(args[0]), content) or "")
        if args
        else None
    )
    if table is None:
        return None
    kind = {
        "leftJoin": "LEFT JOIN",
        "leftOuterJoin": "LEFT JOIN",
        "rightJoin": "RIGHT JOIN",
        "rightOuterJoin": "RIGHT JOIN",
        "fullOuterJoin": "FULL JOIN",
        "crossJoin": "CROSS JOIN",
    }.get(method, "JOIN")
    rest = [_unwrap(a) for a in args[1:]]
    if not rest:
        return (
            f" {kind} {_knex_mapped(table, mapper)}" if method == "crossJoin" else None
        )
    pairs = []
    if len(rest) == 1 and rest[0] is not None and rest[0].type == "object":
        for pair in rest[0].named_children:
            left = _script_key(pair.child_by_field_name("key"), content)
            right = _script_string(_unwrap(pair.child_by_field_name("value")), content)
            if pair.type != "pair" or not left or not right:
                return None
            pairs.append((left, right))
    else:
        texts = [_script_string(a, content) for a in rest]
        if len(texts) == 3 and texts[1] is not None:
            texts = [texts[0], texts[2]]
        if len(texts) != 2 or None in texts:
            return None
        pairs.append(tuple(texts))
    column = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)?")
    if not all(column.fullmatch(a) and column.fullmatch(b) for a, b in pairs):
        return None
    table = _knex_mapped(table, mapper)
    return f" {kind} {table} ON " + " AND ".join(
        f"{_knex_mapped(a, mapper)} = {_knex_mapped(b, mapper)}" for a, b in pairs
    )


def _knex_statement(table, calls, content, writes, mapper=None, keyed=()):
    """A Knex query written out as SQL, for its columns: ``calls`` are
    (method, argument nodes) of the chain on one table. Selected columns
    (select, first, pluck, column, distinct, returning), the columns
    conditions name (a column and a value, or an object of columns and
    values; orderBy and groupBy too) and the columns a write sets (the
    keys of the inserted or updated objects, ``update('a', v)``,
    ``increment('a')``). A query reading through joins joins their tables
    on the columns the join names. A raw clause, a join whose condition is a
    callback, or a clause whose columns the code does not fix leaves the
    query unwritten: "" then. ``keyed`` are columns the query picks rows
    by besides its conditions (a key the builder's method compares)."""
    columns, conditions, sets, joins = [], [], [], []
    conditions.extend(keyed)
    deleting = False
    for method, args in calls:
        if "Raw" in method:
            return ""
        if method in KNEX_TABLE_METHODS - {"table", "from", "into"}:
            joined = _knex_join(method, args, content, mapper)
            if joined is None:
                return ""
            joins.append(joined)
            continue
        if method in ("del", "delete"):
            deleting = True
        elif method in KNEX_COLUMNS:
            for arg in args:
                if arg.type == "object" and method == "first":
                    continue
                names = _knex_names(arg, content)
                if names is None:
                    return ""
                columns.extend(names)
        elif method in KNEX_CONDITIONS:
            if not args:
                continue
            first = _unwrap(args[0])
            if first is not None and first.type == "object":
                names = _knex_names(first, content, keys=True)
            elif first is not None and first.type in (
                "arrow_function",
                "function_expression",
            ):
                return ""  # Nested conditions.
            else:
                names = _knex_names(first, content)
            if names is None:
                return ""
            conditions.extend(names)
        elif method in KNEX_SETS:
            if not args:
                return ""
            if method in ("increment", "decrement") or (
                method == "update" and _unwrap(args[0]).type == "string"
            ):
                names = _knex_names(args[0], content)
            else:
                names = _knex_names(args[0], content, keys=True)
            if not names:
                return ""
            sets.extend(names)
    # The names as the configured identifier mapper writes them.
    table = _knex_mapped(table, mapper)
    columns = [_knex_mapped(c, mapper) for c in columns]
    conditions = [_knex_mapped(c, mapper) for c in conditions]
    sets = [_knex_mapped(c, mapper) for c in sets]
    where = (
        " WHERE " + " AND ".join(f"{c} = ?" for c in dict.fromkeys(conditions))
        if conditions
        else ""
    )
    sets = list(dict.fromkeys(sets))
    if writes and joins:
        return ""  # A write through a join: its columns are not read.
    if writes and deleting:
        return f"DELETE FROM {table}{where}" if where else ""
    if writes and sets and any(m == "insert" or m == "upsert" for m, _ in calls):
        return (
            f"INSERT INTO {table} ({', '.join(sets)}) "
            f"VALUES ({', '.join('?' * len(sets))})"
        )
    if writes and sets:
        return f"UPDATE {table} SET {', '.join(f'{c} = ?' for c in sets)}{where}"
    if writes:
        return ""
    selected = ", ".join(dict.fromkeys(columns)) or "*"
    return f"SELECT {selected} FROM {table}{''.join(joins)}{where}"


def _unwrap_type(node):
    """The expression without await and parentheses (type assertions kept)."""
    while node is not None and node.type in (
        "await_expression",
        "parenthesized_expression",
    ):
        node = node.named_children[0] if node.named_children else None
    return node


def script_string_constants(root, content):
    """{name: text} of the top-level ``const X = 'text'`` declarations of a
    JavaScript or TypeScript module (exported or not); a name declared
    more than once is left out."""
    found, seen = {}, set()
    for node in root.named_children:
        if node.type == "export_statement":
            node = node.child_by_field_name("declaration") or node
        if node.type == "enum_declaration":
            # The string members of a top-level enum, as "Enum.Member".
            enum = node.child_by_field_name("name")
            body = node.child_by_field_name("body")
            if enum is None or body is None:
                continue
            for member in body.named_children:
                if member.type != "enum_assignment":
                    continue
                key = member.child_by_field_name("name")
                text = _script_string(member.child_by_field_name("value"), content)
                if key is None or not text:
                    continue
                name = f"{_text(enum, content)}.{_text(key, content).strip(chr(34) + chr(39))}"
                if name in seen:
                    found.pop(name, None)
                else:
                    found[name] = text
                seen.add(name)
            continue
        if node.type != "lexical_declaration" or not any(
            c.type == "const" for c in node.children
        ):
            continue
        for declarator in node.named_children:
            if declarator.type != "variable_declarator":
                continue
            target = declarator.child_by_field_name("name")
            if target is None or target.type != "identifier":
                continue
            name = _text(target, content)
            text = _script_string(
                _unwrap(declarator.child_by_field_name("value")), content
            )
            if name in seen:
                found.pop(name, None)
            elif text:
                found[name] = text
            seen.add(name)
    return found


_SCRIPT_SCOPES = (
    "function_declaration",
    "function_expression",
    "arrow_function",
    "method_definition",
    "generator_function_declaration",
    "class_body",
)


def _script_declares(scope, name, content):
    """Whether a function (or class body) declares ``name`` anywhere in
    it: a parameter, variable, function or class."""
    for node in _descendants(scope, "identifier"):
        if _text(node, content) != name or node.parent is None:
            continue
        parent = node.parent
        if (
            parent.type
            in ("variable_declarator", "function_declaration", "class_declaration")
            and parent.child_by_field_name("name") == node
        ) or parent.type in (
            "formal_parameters",
            "required_parameter",
            "optional_parameter",
            "assignment_pattern",
            "shorthand_property_identifier_pattern",
            "array_pattern",
            "rest_pattern",
        ):
            return True
        if (
            parent.type == "arrow_function"
            and parent.child_by_field_name("parameter") == node
        ):
            return True
    return False


def _script_constant(node, content, constants):
    """The text of the module-level string constant an identifier names,
    or of the string member of a module-level enum (``Enum.Member``), when
    no function or class around it declares that name too."""
    if not constants or node is None:
        return None
    if node.type == "member_expression":
        obj = node.child_by_field_name("object")
        prop = node.child_by_field_name("property")
        if obj is None or prop is None or obj.type != "identifier":
            return None
        text = constants.get(f"{_text(obj, content)}.{_text(prop, content)}")
        node = obj
        name = _text(obj, content)
    elif node.type == "identifier":
        name = _text(node, content)
        text = constants.get(name)
    else:
        return None
    if text is None:
        return None
    up = node.parent
    while up is not None:
        if up.type in _SCRIPT_SCOPES and _script_declares(up, name, content):
            return None
        up = up.parent
    return text


def _knex_table(name):
    """The table of a Knex table argument: alias (``t as x``) and schema
    dropped; None for an empty name."""
    name = re.split(r"\s+as\s+", name.strip(), maxsplit=1, flags=re.I)[0]
    name = name.rsplit(".", 1)[-1].strip()
    return name or None


def extract_knex(
    tree,
    content,
    file,
    definitions,
    project=False,
    constants=None,
    mapper=None,
    models=None,
    relations=None,
):
    """Tables of Knex queries in a file that imports knex or lies below a
    package.json depending on it (``project``). A Knex instance is a name
    ``knex`` or a ``.knex`` (or private ``.#knex``) property, a name the file binds to a call of the
    imported knex factory, a parameter typed ``Knex``/``Knex.Transaction``,
    or a parameter of a callback passed to an instance's ``transaction``.
    ``K('t')``, ``K.table('t')`` and ``K.batchInsert('t', ...)`` name a
    table, and so do ``table``/``from``/``into``/``*join`` in a chain rooted
    at an instance (outside ``K.schema``). A chain with ``insert``,
    ``update``, ``del``, ``truncate``, ``increment``, ``decrement``,
    ``upsert`` or ``merge`` (or a query held in a variable that one of
    those is later called on, in the same function) writes its table, and
    also reads it with select, first, pluck or an aggregate; any other
    reads, and a joined table is always read. Names of common table
    expressions the file defines (``.with('x', ...)``) are not tables.
    ``K.schema.createTable('t')`` declares the table. A table argument is a
    string literal, or a name bound to one by a module-level ``const`` of
    the file or imported from one of the project's modules (``constants``),
    which no function around it declares again. A use's position is its
    table argument's.

    ``models`` ({name: (table, id column, model key)}) are the objection
    models a name of the file stands for: ``X.query()`` (``this.query()``
    in a static method of one) starts a query on the model's table, and
    its own writing methods (patch, deleteById, insertGraph, ...) write it.
    ``relations`` ({model key: {relation: (model key or None, table, join
    table or None)}}) are the models' relationMappings: ``relatedQuery``
    and ``$relatedQuery`` start a query on the related table (and its join
    table), and the relations an eager load names
    (``withGraphFetched('[a, b.c]')``) are read. ``$query()`` on an
    instance of a model queries the model's table: ``this`` in a method of
    a model, a name typed as the model, or one assigned from a query of
    it."""
    models = models or {}
    relations = relations or {}
    owners = defaultdict(set)
    for key, named in relations.items():
        for name in named:
            owners[name].add(key)
    if (
        not (models and b".query(" in content)
        and b"knex" not in content
        and b"Knex" not in content
    ):
        return []
    root = tree.root_node
    bindings = script_bindings(root, content)
    factories = {
        local for local, (source, _) in bindings.items() if source in KNEX_MODULES
    }
    if not project and not factories and not models:
        return []

    # Fields and parameters typed as a model class (ModelClass<User>,
    # typeof User): the model they hold.
    typed_models = {}
    for kind, name_field in (
        ("required_parameter", "pattern"),
        ("optional_parameter", "pattern"),
        ("public_field_definition", "name"),
        ("property_signature", "name"),
    ):
        for node in _descendants(root, kind) if models else ():
            target = node.child_by_field_name(name_field)
            annotation = node.child_by_field_name("type")
            if target is None or annotation is None:
                continue
            match = re.fullmatch(
                r"(?:([\w$.]+)\s*<\s*([A-Za-z_$][\w$]*)\s*>"
                r"|typeof\s+([A-Za-z_$][\w$]*))",
                _text(annotation, content).lstrip(": ").strip(),
            )
            if match is None:
                continue
            if match.group(1) is not None:
                # objection's ModelClass, imported by name or through the
                # module (objection.ModelClass).
                head, _, member = match.group(1).partition(".")
                bound = bindings.get(head)
                if bound is None or bound[0] not in OBJECTION_MODULES:
                    continue
                if (bound[1], member) not in (
                    ("ModelClass", ""),
                    ("*", "ModelClass"),
                    ("default", "ModelClass"),
                ):
                    continue
            model = models.get(match.group(2) or match.group(3))
            if model:
                typed_models[_text(target, content)] = model

    def enclosing_method(node):
        """The method a node is in (not through a nested function), and its
        class's model, or (None, None)."""
        scope = node.parent
        while scope is not None and scope.type not in (
            "method_definition",
            "function_declaration",
            "function_expression",
        ):
            scope = scope.parent
        if scope is None or scope.type != "method_definition":
            return None, None
        owner = scope.parent.parent if scope.parent is not None else None
        name = owner.child_by_field_name("name") if owner is not None else None
        return scope, models.get(_text(name, content)) if name is not None else None

    def static(method):
        return any(_text(c, content) == "static" for c in method.children)

    def model_class(receiver):
        """The model a receiver names as a class: X, a field or parameter
        typed as its class, or ``this`` in a static method of it."""
        if receiver is None:
            return None
        if receiver.type == "identifier":
            written = _text(receiver, content)
            return models.get(written) or typed_models.get(written)
        if receiver.type == "member_expression":
            # this.users, a field typed as a model class.
            return typed_models.get(
                _text(receiver.child_by_field_name("property"), content)
            )
        if receiver.type == "this":
            method, model = enclosing_method(receiver)
            return model if method is not None and static(method) else None
        return None

    def model_instance(receiver):
        """The model a receiver is an instance of: ``this`` in a method of
        it, a name typed as it, or a name the file assigns only from
        queries of it."""
        if receiver is None:
            return None
        if receiver.type == "this":
            method, model = enclosing_method(receiver)
            return model if method is not None and not static(method) else None
        if receiver.type != "identifier":
            return None
        written = _text(receiver, content)
        scope = receiver.parent
        while scope is not None:
            if scope.type in SCRIPT_SCOPES:
                found = instance_models.get((scope.id, written))
                if found is not None:
                    return found or None
            scope = scope.parent
        return None

    def related(model, name):
        """(table, id column, key, join tables) of a model's relation;
        None when unknown."""
        key = model[2] if model else None
        if key is None:
            # An instance of no known model: the one model declaring it.
            keys = owners.get(name, set())
            if len(keys) != 1:
                return None
            key = next(iter(keys))
        found = relations.get(key, {}).get(name)
        if found is None:
            return None
        target, table, through = found
        return (table, None, target, (through,) if through else ())

    def model_root(node):
        """(table, id column, model key, join tables) when ``node`` starts
        an objection query: ``X.query()``, ``X.relatedQuery('r')``,
        ``inst.$query()`` or ``inst.$relatedQuery('r')``; else None."""
        if node is None or node.type != "call_expression":
            return None
        function = _unwrap(node.child_by_field_name("function"))
        if function is None or function.type != "member_expression":
            return None
        method = _text(function.child_by_field_name("property"), content)
        if method not in ("query", "relatedQuery", "$query", "$relatedQuery"):
            return None
        receiver = _unwrap(function.child_by_field_name("object"))
        if method == "query":
            model = model_class(receiver)
            return (*model, ()) if model else None
        if method == "$query":
            model = model_instance(receiver)
            return (*model, ()) if model else None
        arguments = node.child_by_field_name("arguments")
        first = next(iter(arguments.named_children), None) if arguments else None
        name = _script_string(first, content)
        if not name:
            return None
        if method == "relatedQuery":
            model = model_class(receiver)
            return related(model, name) if model else None
        return related(model_instance(receiver), name)

    def model_query(node):
        return model_root(node)

    def chain_start(node):
        """The innermost call of a member-call chain (``X.query()`` of
        ``X.query().where(...).first()``)."""
        node = _unwrap(node)
        while node is not None and node.type == "call_expression":
            function = _unwrap(node.child_by_field_name("function"))
            if function is None or function.type != "member_expression":
                return node
            inner = _unwrap(function.child_by_field_name("object"))
            if inner is None or inner.type != "call_expression":
                return node
            node = inner
        return node

    # Names holding a model's instances, by the function (or file) that
    # declares them: typed as the model, or assigned from a query of it
    # (every declaration of the name there agreeing).
    instance_models = {}
    if models:
        seen = defaultdict(set)
        for kind, name_field in (
            ("required_parameter", "pattern"),
            ("optional_parameter", "pattern"),
            ("public_field_definition", "name"),
            ("variable_declarator", "name"),
        ):
            for node in _descendants(root, kind):
                target = node.child_by_field_name(name_field)
                if target is None or target.type != "identifier":
                    continue
                annotation = node.child_by_field_name("type")
                model = None
                if annotation is not None:
                    parts = {
                        p.strip()
                        for p in _text(annotation, content).lstrip(": ").split("|")
                    } - {"undefined", "null"}
                    if len(parts) == 1:
                        model = models.get(next(iter(parts)))
                elif kind == "variable_declarator":
                    value = node.child_by_field_name("value")
                    model = model_root(chain_start(value))
                    model = model[:3] if model and model[2] else None
                scope = node.parent
                while scope is not None and scope.type not in SCRIPT_SCOPES:
                    scope = scope.parent
                if scope is not None:
                    seen[scope.id, _text(target, content)].add(model)
        # False: declared there, not as one model.
        instance_models = {
            key: (next(iter(found)) if len(found) == 1 else False) or False
            for key, found in seen.items()
        }

    instances = {"knex"}
    for declarator in _descendants(root, "variable_declarator"):
        target = declarator.child_by_field_name("name")
        value = _unwrap(declarator.child_by_field_name("value"))
        if target is None or target.type != "identifier" or value is None:
            continue
        if value.type == "call_expression":
            function = value.child_by_field_name("function")
            if (
                function is not None
                and function.type == "identifier"
                and _text(function, content) in factories
            ):
                instances.add(_text(target, content))
            # require('knex')(config)
            elif (
                function is not None
                and function.type == "call_expression"
                and _text(function, content).replace('"', "'") in ("require('knex')",)
            ):
                instances.add(_text(target, content))

    def knex_type(annotation, aliases=()):
        """Whether a type annotation is Knex, Knex.Transaction,
        Knex.QueryBuilder, a type alias of the file for one of them, or a
        union of them."""
        if annotation is None:
            return False
        text = _text(annotation, content).lstrip(": ").strip()
        return all(
            part.strip() in KNEX_TYPES or part.strip() in aliases
            for part in text.split("|")
        )

    # Type aliases of the file for Knex types (type Connection = Knex |
    # Knex.Transaction), declared once.
    declared = Counter(
        _text(node.child_by_field_name("name"), content)
        for node in _descendants(root, "type_alias_declaration")
        if node.child_by_field_name("name") is not None
    )
    knex_aliases = frozenset(
        _text(node.child_by_field_name("name"), content)
        for node in _descendants(root, "type_alias_declaration")
        if node.child_by_field_name("name") is not None
        and declared[_text(node.child_by_field_name("name"), content)] == 1
        and node.child_by_field_name("type_parameters") is None
        and knex_type(node.child_by_field_name("value"))
    )

    # Fields and properties the file types as Knex: x.f and this.f are
    # instances, and so is a name destructured as f.
    fields = set()
    for kind, name_field in (
        ("required_parameter", "pattern"),
        ("optional_parameter", "pattern"),
        ("property_signature", "name"),
        ("public_field_definition", "name"),
    ):
        for node in _descendants(root, kind):
            target = node.child_by_field_name(name_field)
            if target is None or not knex_type(
                node.child_by_field_name("type"), knex_aliases
            ):
                continue
            if target.type == "identifier" and kind.endswith("_parameter"):
                instances.add(_text(target, content))
            # Properties, and constructor parameter properties
            # (private readonly db: Knex).
            if not kind.endswith("_parameter") or any(
                c.type in ("accessibility_modifier", "readonly")
                or _text(c, content) == "readonly"
                for c in node.children
            ):
                fields.add(_text(target, content))
    for declarator in _descendants(root, "variable_declarator"):
        target = declarator.child_by_field_name("name")
        value = _unwrap_type(declarator.child_by_field_name("value"))
        if (
            target is not None
            and target.type == "identifier"
            and value is not None
            and value.type == "as_expression"
            and knex_type(value.named_children[-1], knex_aliases)
        ):
            instances.add(_text(target, content))
    for pattern in _descendants(root, "shorthand_property_identifier_pattern"):
        if _text(pattern, content) in fields:
            instances.add(_text(pattern, content))
    instances -= factories - {"knex"}

    def instance(node):
        node = _unwrap(node)
        if node is None:
            return False
        if model_query(node) is not None:
            return True
        if node.type == "identifier":
            return _text(node, content) in instances
        if node.type == "member_expression":
            prop = _text(node.child_by_field_name("property"), content)
            return prop in ("knex", "#knex") or prop in fields
        if node.type == "binary_expression" and _text(
            node.child_by_field_name("operator"), content
        ) in ("||", "??"):
            # (trx || db): either side is what the query runs on.
            return instance(node.child_by_field_name("left")) or instance(
                node.child_by_field_name("right")
            )
        return False

    # Parameters of callbacks passed to K.transaction(...).
    for call in _descendants(root, "call_expression"):
        function = call.child_by_field_name("function")
        if (
            function is None
            or function.type != "member_expression"
            or _text(function.child_by_field_name("property"), content) != "transaction"
            or not instance(function.child_by_field_name("object"))
        ):
            continue
        arguments = call.child_by_field_name("arguments")
        for callback in arguments.named_children if arguments is not None else []:
            if callback.type not in ("arrow_function", "function_expression"):
                continue
            parameters = callback.child_by_field_name(
                "parameters"
            ) or callback.child_by_field_name("parameter")
            if parameters is None:
                continue
            first = (
                parameters
                if parameters.type == "identifier"
                else next(iter(parameters.named_children), None)
            )
            if first is not None and first.type in (
                "required_parameter",
                "optional_parameter",
            ):
                first = first.child_by_field_name("pattern")
            if first is not None and first.type == "identifier":
                instances.add(_text(first, content))

    def method(call):
        function = call.child_by_field_name("function")
        if function is not None and function.type == "member_expression":
            return _text(function.child_by_field_name("property"), content)
        return None

    def chain_root(node):
        """(root expression, methods called below it) of a builder chain,
        or None when the chain passes through ``.schema``."""
        methods = []
        node = _unwrap(node)
        while node is not None:
            if instance(node):
                return node, methods
            if node.type == "call_expression":
                function = _unwrap(node.child_by_field_name("function"))
                if instance(function):
                    return function, methods
                node = function
            elif node.type == "member_expression":
                prop = _text(node.child_by_field_name("property"), content)
                if prop == "schema":
                    return None
                methods.append(prop)
                node = _unwrap(node.child_by_field_name("object"))
            else:
                return None
        return None

    def chain_calls(call, top):
        """(method, argument nodes) of each call of the chain from its root
        to ``top``, in the order they run."""
        calls = []
        node = _unwrap(top)
        while node is not None and node.type == "call_expression":
            function = _unwrap(node.child_by_field_name("function"))
            arguments = node.child_by_field_name("arguments")
            args = [
                c
                for c in (arguments.named_children if arguments is not None else [])
                if c.type != "comment"
            ]
            if function is None or function.type != "member_expression":
                break
            calls.append(
                (_text(function.child_by_field_name("property"), content), args)
            )
            node = _unwrap(function.child_by_field_name("object"))
        return calls[::-1]

    def held_calls(top):
        """(method, argument nodes) of the calls made, after it, on the
        variable a query is assigned to, in the function holding it, in the
        order they are written: each chain the variable starts."""
        holder = top.parent
        target = holder.child_by_field_name("name")
        local = _text(target, content)
        scope = holder
        while scope.parent is not None and scope.type not in (
            "function_declaration",
            "function_expression",
            "arrow_function",
            "method_definition",
            "program",
        ):
            scope = scope.parent
        found = []
        for use in _descendants(scope, "member_expression"):
            obj = use.child_by_field_name("object")
            if (
                obj is None
                or obj.type != "identifier"
                or _text(obj, content) != local
                or use.start_byte < holder.end_byte
                or use.parent is None
                or use.parent.type != "call_expression"
                or use.parent.child_by_field_name("function") != use
            ):
                continue
            _, outer = chain_above(use.parent)
            found.extend(chain_calls(None, outer))
        return found

    def chain_above(call):
        """The methods called on the chain above this call, and its top."""
        methods, top = [], call
        while True:
            parent = top.parent
            while parent is not None and parent.type in (
                "await_expression",
                "parenthesized_expression",
                "non_null_expression",
                "as_expression",
            ):
                top, parent = parent, parent.parent
            if (
                parent is not None
                and parent.type == "member_expression"
                and parent.parent is not None
                and parent.parent.type == "call_expression"
                and parent.parent.child_by_field_name("function") == parent
            ):
                methods.append(_text(parent.child_by_field_name("property"), content))
                top = parent.parent
            else:
                return methods, top

    def held_methods(top):
        """Methods later called on a variable a query is assigned to, in the
        same function; None when the query is not held."""
        holder = top.parent
        if holder is None or holder.type != "variable_declarator":
            return None
        target = holder.child_by_field_name("name")
        if target is None or target.type != "identifier":
            return None
        local = _text(target, content)
        scope = holder
        while scope.parent is not None and scope.type not in (
            "function_declaration",
            "function_expression",
            "arrow_function",
            "method_definition",
            "program",
        ):
            scope = scope.parent
        found = set()
        for use in _descendants(scope, "member_expression"):
            obj = use.child_by_field_name("object")
            if (
                obj is not None
                and obj.type == "identifier"
                and (_text(obj, content) == local)
            ):
                outer = use
                while (
                    outer.parent is not None
                    and outer.parent.type == "call_expression"
                    and outer.parent.child_by_field_name("function") == outer
                ):
                    found.add(_text(outer.child_by_field_name("property"), content))
                    call = outer.parent
                    if (
                        call.parent is not None
                        and call.parent.type == "member_expression"
                    ):
                        outer = call.parent
                    else:
                        break
        return found

    # Common table expressions the file names (.with('x', ...)) are not
    # tables.
    ctes = set()
    for call in _descendants(root, "call_expression"):
        if method(call) in ("with", "withRecursive", "withMaterialized"):
            arguments = call.child_by_field_name("arguments")
            first = next(iter(arguments.named_children), None) if arguments else None
            name = _script_string(first, content)
            if name:
                ctes.add(name.strip().lower())

    def model_use(call, table, id_column, key=None, joined_tables=()):
        """The uses of an objection model's query: its table, with the
        builder's own methods read as the Knex ones they run, the join
        tables of a related query, and the tables of the relations its
        eager loads name."""
        above, top = chain_above(call)
        methods = set(above)
        held = held_methods(top)
        if held:
            methods |= held
        writes = bool(methods & (KNEX_WRITES | OBJECTION_WRITES))
        reads = not writes or bool(methods & KNEX_READS)
        written = _knex_table_sql(table) or table
        texts = ()
        if not held and not methods & OBJECTION_GRAPH_WRITES:
            calls, keyed = [], []
            for method, args in chain_calls(call, top):
                if method in OBJECTION_BY_ID:
                    if id_column is None:
                        calls = None
                        break
                    keyed.append(id_column)
                    args = args[1:]
                calls.append((OBJECTION_SETS.get(method, method), args))
            if calls is not None:
                text = _knex_statement(
                    written,
                    calls,
                    content,
                    writes,
                    mapper,
                    keyed,
                )
                texts = (text,) if text else ()
        where = call.child_by_field_name("function").child_by_field_name("property")
        caller = _innermost(definitions, file, call)
        line, column = where.start_point.row + 1, where.start_point.column

        def use(name, reads, writes, texts=()):
            return KnexUse(
                file,
                caller,
                _knex_mapped(name, mapper),
                reads,
                writes,
                False,
                line,
                column,
                texts,
                True,
            )

        uses = [use(table, reads, writes, texts)]
        uses.extend(use(t, reads, writes) for t in joined_tables)
        # Eager loads read the tables of the relations they name.
        for method, args in chain_calls(call, top):
            if method not in OBJECTION_EAGER or not args:
                continue
            expression = _script_string(args[0], content)
            if expression is None:
                continue
            for path in objection_relation_paths(expression):
                owner = key
                for name in path:
                    found = relations.get(owner, {}).get(name) if owner else None
                    if found is None:
                        break
                    owner, name_table, through = found
                    uses.extend(use(t, True, False) for t in (name_table, through) if t)
        return uses

    found = []
    for call in _descendants(root, "call_expression"):
        function = _unwrap(call.child_by_field_name("function"))
        arguments = call.child_by_field_name("arguments")
        args = arguments.named_children if arguments is not None else []
        model = model_query(call)
        if model is not None:
            found.extend(model_use(call, *model))
            continue
        if not args or function is None:
            continue
        name = (
            _script_string(args[0], content)
            or _script_constant(args[0], content, constants)
            or _script_prefixed(args[0], content)
        )
        if not name:
            continue
        declares, joined = False, False
        if instance(function):
            below = []
        elif function.type == "member_expression":
            prop = _text(function.child_by_field_name("property"), content)
            obj = _unwrap(function.child_by_field_name("object"))
            if prop in ("createTable", "createTableIfNotExists"):
                schema = obj
                while (
                    schema is not None
                    and schema.type == "call_expression"
                    and method(schema) == "withSchema"
                ):
                    schema = _unwrap(
                        schema.child_by_field_name("function").child_by_field_name(
                            "object"
                        )
                    )
                if not (
                    schema is not None
                    and schema.type == "member_expression"
                    and _text(schema.child_by_field_name("property"), content)
                    == "schema"
                    and instance(schema.child_by_field_name("object"))
                ):
                    continue
                declares, below = True, []
            elif prop == "batchInsert" and instance(obj):
                below = ["insert"]
            elif prop in KNEX_TABLE_METHODS:
                rooted = chain_root(obj)
                if rooted is None:
                    continue
                below = rooted[1]
                joined = prop not in ("table", "from", "into")
            else:
                continue
        else:
            continue
        table = _knex_table(name)
        if table is None or (not declares and table.lower() in ctes):
            continue
        # The table as the configured identifier mapper writes it.
        table = _knex_mapped(table, mapper)
        above, top = chain_above(call)
        methods = set(below) | set(above)
        held = None if declares else held_methods(top)
        if held:
            methods |= held
        # A joined table is read whatever the query does to its own table.
        writes = not declares and not joined and bool(methods & KNEX_WRITES)
        reads = not declares and (not writes or bool(methods & KNEX_READS))
        texts = ()
        if not declares and not joined:
            # The query's own table: its clauses written out as SQL (a table
            # after a prefix the code does not fix kept marked; an alias
            # kept for the columns that name it).
            written = (
                name.strip()
                if name.startswith("\x00")
                and re.fullmatch(r"\x00[A-Za-z_]\w*", name.strip())
                else _knex_table_sql(name)
            )
            calls = chain_calls(call, top)
            if written and held is None:
                texts = (_knex_statement(written, calls, content, writes, mapper),)
            elif written:
                # A query held in a variable: the calls made on it later in
                # the function build on it (Knex builders change in place),
                # reading with every clause but the writes, and writing with
                # all of them.
                later = held_calls(top)
                texts = (
                    (
                        _knex_statement(
                            written,
                            calls + [c for c in later if c[0] not in KNEX_WRITES],
                            content,
                            False,
                            mapper,
                        )
                        if reads
                        else ""
                    ),
                    (
                        _knex_statement(written, calls + later, content, True, mapper)
                        if writes
                        else ""
                    ),
                )
            texts = tuple(t for t in texts if t)
        found.append(
            KnexUse(
                file,
                _innermost(definitions, file, call),
                table,
                reads,
                writes,
                declares,
                args[0].start_point.row + 1,
                args[0].start_point.column,
                texts,
            )
        )
    return found



# Knex schema builder column types: the first argument names the column.
KNEX_COLUMN_TYPES = frozenset(
    {
        "increments",
        "bigIncrements",
        "integer",
        "bigInteger",
        "bigint",
        "tinyint",
        "smallint",
        "mediumint",
        "text",
        "string",
        "float",
        "double",
        "decimal",
        "boolean",
        "bool",
        "date",
        "datetime",
        "time",
        "timestamp",
        "binary",
        "enum",
        "enu",
        "json",
        "jsonb",
        "uuid",
        "geometry",
        "geography",
        "point",
        "specificType",
    }
)


def extract_knex_schema(tree, content, file, constants=None, mapper=None):
    """[(line, SQL text, column lines)] of the Knex schema builder calls of
    a migration file (column lines: where each column of a CREATE TABLE is
    added, one column a line of the text after its first), written out as SQL so its migrations replay as SQL files do:
    ``schema.createTable('t', t => {...})`` (CREATE TABLE with each column
    a column type method names, ``timestamps()`` adding created_at and
    updated_at, ``increments()`` id), ``schema.alterTable`` or
    ``schema.table`` (columns added, ``dropColumn(s)``, ``renameColumn``,
    ``dropTimestamps``), ``dropTable(IfExists)`` and ``renameTable``. A
    call inside the migration's ``down`` (which undoes ``up``) is left out,
    and so is a table name the code does not fix (a string literal, or a
    module-level constant, ``constants``, is fixed)."""
    if b"schema" not in content or (b"knex" not in content and b"Knex" not in content):
        return []

    def in_down(node):
        while node is not None:
            name = None
            if node.type in ("function_declaration", "method_definition", "pair"):
                name = node.child_by_field_name("name") or node.child_by_field_name(
                    "key"
                )
            elif node.type == "variable_declarator":
                name = node.child_by_field_name("name")
            elif node.type == "assignment_expression":
                left = node.child_by_field_name("left")
                if left is not None and left.type == "member_expression":
                    name = left.child_by_field_name("property")
            if name is not None and _text(name, content).strip("'\"") == "down":
                return True
            node = node.parent
        return False

    def column_calls(callback):
        """(method, first argument node, second, call line) of each call
        on the callback's table parameter, in order."""
        parameters = callback.child_by_field_name(
            "parameters"
        ) or callback.child_by_field_name("parameter")
        if parameters is None:
            return None
        first = (
            parameters
            if parameters.type == "identifier"
            else next(iter(parameters.named_children), None)
        )
        if first is not None and first.type in (
            "required_parameter",
            "optional_parameter",
        ):
            first = first.child_by_field_name("pattern")
        if first is None or first.type != "identifier":
            return None
        param = _text(first, content)
        found = []
        for call in _descendants(callback, "call_expression"):
            function = _unwrap(call.child_by_field_name("function"))
            if (
                function is None
                or function.type != "member_expression"
                or _text(function.child_by_field_name("object"), content) != param
            ):
                continue
            arguments = call.child_by_field_name("arguments")
            args = [
                c
                for c in (arguments.named_children if arguments is not None else [])
                if c.type != "comment"
            ]
            found.append(
                (
                    _text(function.child_by_field_name("property"), content),
                    args,
                    call.start_point.row + 1,
                )
            )
        return found

    def name_of(node):
        node = _unwrap(node)
        text = _script_string(node, content) or _script_constant(
            node, content, constants
        )
        if text is None or not re.fullmatch(r"[A-Za-z_][\w.]*", text.strip()):
            return None
        return _knex_mapped(text.strip().rsplit(".", 1)[-1], mapper)

    statements = []
    for call in _descendants(tree.root_node, "call_expression"):
        function = _unwrap(call.child_by_field_name("function"))
        if function is None or function.type != "member_expression":
            continue
        op = _text(function.child_by_field_name("property"), content)
        if op not in (
            "createTable",
            "createTableIfNotExists",
            "alterTable",
            "table",
            "dropTable",
            "dropTableIfExists",
            "renameTable",
        ):
            continue
        schema = _unwrap(function.child_by_field_name("object"))
        while (
            schema is not None
            and schema.type == "call_expression"
            and _text(
                _unwrap(schema.child_by_field_name("function")).child_by_field_name(
                    "property"
                )
                or schema,
                content,
            )
            == "withSchema"
        ):
            schema = _unwrap(
                _unwrap(schema.child_by_field_name("function")).child_by_field_name(
                    "object"
                )
            )
        if (
            schema is None
            or schema.type != "member_expression"
            or _text(schema.child_by_field_name("property"), content) != "schema"
            or in_down(call)
        ):
            continue
        arguments = call.child_by_field_name("arguments")
        args = [
            c
            for c in (arguments.named_children if arguments is not None else [])
            if c.type != "comment"
        ]
        table = name_of(args[0]) if args else None
        if table is None:
            continue
        line = call.start_point.row + 1
        if op in ("dropTable", "dropTableIfExists"):
            statements.append((line, f"DROP TABLE {table};", ()))
            continue
        if op == "renameTable":
            to = name_of(args[1]) if len(args) > 1 else None
            if to:
                statements.append((line, f"ALTER TABLE {table} RENAME TO {to};", ()))
            continue
        callback = _unwrap(args[1]) if len(args) > 1 else None
        calls = (
            column_calls(callback)
            if callback is not None
            and callback.type in ("arrow_function", "function_expression")
            else None
        )
        if calls is None:
            continue
        added, changes = [], []
        for method, margs, at in calls:
            column = name_of(margs[0]) if margs else None
            if method in KNEX_COLUMN_TYPES:
                if column is None and method in ("increments", "bigIncrements"):
                    column = "id"
                if column is not None:
                    added.append((at, column))
            elif method == "timestamps":
                added += [(at, "created_at"), (at, "updated_at")]
            elif method == "dropTimestamps":
                changes += [
                    (at, f"ALTER TABLE {table} DROP COLUMN created_at;"),
                    (at, f"ALTER TABLE {table} DROP COLUMN updated_at;"),
                ]
            elif method in ("dropColumn", "dropColumns"):
                for arg in margs:
                    dropped = name_of(arg)
                    if dropped:
                        changes.append(
                            (at, f"ALTER TABLE {table} DROP COLUMN {dropped};")
                        )
            elif method == "renameColumn" and len(margs) > 1:
                to = name_of(margs[1])
                if column and to:
                    changes.append(
                        (at, f"ALTER TABLE {table} RENAME COLUMN {column} TO {to};")
                    )
        if op.startswith("create"):
            # One column a line, each placed at the call that adds it.
            body = list({c: (a, c) for a, c in added}.values())
            if body:
                statements.append(
                    (
                        line,
                        f"CREATE TABLE {table} (\n"
                        + ",\n".join(f"  {c} TEXT" for _, c in body)
                        + "\n);",
                        tuple(a for a, _ in body),
                    )
                )
        else:
            for at, column in added:
                statements.append(
                    (at, f"ALTER TABLE {table} ADD COLUMN {column} TEXT;", ())
                )
        statements.extend((at, text, ()) for at, text in changes)
    return statements


def knex_schema_ddl(file, statements, reader="knex-schema"):
    """(tables, changes) of a Knex migration file's schema statements
    (``extract_knex_schema``), read as a SQL file's and placed where the
    code writes them, for ``replay_tables``."""
    tables, changes = [], []
    for line, text, column_lines in statements:
        content = text.encode()
        for table in extract_ddl(file, content) or ():
            tables.append(
                replace(
                    table,
                    line=line,
                    reader=reader,
                    columns=tuple(
                        (name, file, column_lines[at - 2])
                        for name, _, at in table.columns
                        if 0 <= at - 2 < len(column_lines)
                    ),
                )
            )
        dropped = extract_schema_changes(file, content) or ((), ())
        changes += [replace(c, line=line) for c in dropped[0]]
        changes += [
            replace(c, line=line) for c in extract_column_changes(file, content)[0]
        ]
    return tables, changes

# Node SQL drivers and query builders whose query methods take SQL text.
SCRIPT_SQL_MODULES = (
    "pg",
    "pg-pool",
    "pg-promise",
    "mysql",
    "mysql2",
    "mysql2/promise",
    "mariadb",
    "sqlite3",
    "sqlite",
    "better-sqlite3",
    "mssql",
    "tedious",
    "oracledb",
    "@neondatabase/serverless",
    "@vercel/postgres",
    "@libsql/client",
    "@planetscale/database",
    "knex",
    # Clients whose queries are tagged templates (sql`SELECT ...`).
    "slonik",
    "postgres",
    "@databases/pg",
    "@databases/mysql",
    "@databases/sqlite",
    "sql-template-strings",
    "sql-template-tag",
)
# Their methods whose first argument is SQL (or pg's {text} config).
SCRIPT_SQL_METHODS = {
    "query",
    "execute",
    "raw",
    "prepare",
    "exec",
    "run",
    "all",
    "get",
    "each",
    "none",
    "one",
    "oneOrNone",
    "many",
    "manyOrNone",
    "any",
}


def _script_sql_text(node, content, depth=0):
    """The SQL text an argument fixes: string literals, template strings
    and ``+`` concatenation, with PLACEHOLDER for what the code does not
    fix; pg's ``{ text: ... }`` config reads its text. None when the
    argument is no text at all."""
    if node is None or depth > 16:
        return None
    if node.type == "parenthesized_expression" and node.named_children:
        return _script_sql_text(node.named_children[0], content, depth + 1)
    if node.type == "string":
        return _script_string(node, content)
    if node.type == "template_string":
        parts = []
        for child in node.named_children:
            if child.type in ("string_fragment", "escape_sequence"):
                parts.append(_text(child, content))
            elif child.type == "template_substitution":
                parts.append(PLACEHOLDER)
        if not node.named_children:
            # Older grammars hold the text between the backticks.
            return _text(node, content)[1:-1]
        return "".join(parts)
    if node.type == "binary_expression":
        if _text(node.child_by_field_name("operator"), content) != "+":
            return None
        left = _script_sql_text(node.child_by_field_name("left"), content, depth + 1)
        right = _script_sql_text(node.child_by_field_name("right"), content, depth + 1)
        if left is None and right is None:
            return None
        return (left if left is not None else PLACEHOLDER) + (
            right if right is not None else PLACEHOLDER
        )
    if node.type == "object":
        for pair in node.named_children:
            if (
                pair.type == "pair"
                and _script_key(pair.child_by_field_name("key"), content) == "text"
            ):
                return _script_sql_text(
                    pair.child_by_field_name("value"), content, depth + 1
                )
    return None


# scip-typescript symbols of TypeORM's raw query methods.
TYPEORM_QUERY_SYMBOL = re.compile(
    r"scip-typescript npm typeorm \S+ .*/"
    r"(Repository|TreeRepository|EntityManager|DataSource|Connection|QueryRunner)"
    r"#query\(\)\."
)


def script_row_types(tree):
    """{(line, column) of a JavaScript or TypeScript call (as
    extract_script_sql places it): ((line, UTF-8 byte column), ...) of
    each type named in its first type argument}: the row type a driver's
    generic query method types its rows with (node-postgres'
    query<Row>, mysql2's query<Row[]>, postgres.js' sql<Row[]>`...`).
    Arrays (Row[], Array<Row>, ReadonlyArray<Row>), parentheses and
    intersections (Row & RowDataPacket) are looked through."""
    found = {}
    for call in _descendants(tree.root_node, "call_expression"):
        typed = call.child_by_field_name("type_arguments")
        first = next(
            (c for c in (typed.named_children if typed else ()) if c.type != "comment"),
            None,
        )
        names = []
        stack = [first] if first is not None else []
        while stack:
            node = stack.pop()
            if node.type == "type_identifier":
                names.append(node)
            elif node.type == "generic_type":
                inner = node.child_by_field_name("type_arguments")
                stack.extend(reversed(inner.named_children) if inner else ())
            elif node.type in (
                "array_type",
                "parenthesized_type",
                "intersection_type",
                "readonly_type",
            ):
                stack.extend(reversed(node.named_children))
        if names:
            found[(call.start_point.row + 1, call.start_point.column)] = tuple(
                (n.start_point.row + 1, n.start_point.column) for n in names
            )
    return found


def script_type_fields(tree, line, column):
    """[(property name, line)] of the TypeScript interface, object type
    alias or class whose name is at ``line`` and UTF-8 byte ``column``;
    None when no such declaration is there. Computed, quoted-with-escapes
    and method members are left out."""
    point = (line - 1, column)
    node = tree.root_node.named_descendant_for_point_range(point, point)
    declaration = node.parent if node is not None else None
    if declaration is None or declaration.child_by_field_name("name") != node:
        return None
    body = declaration.child_by_field_name(
        "value" if declaration.type == "type_alias_declaration" else "body"
    )
    if (
        declaration.type
        not in (
            "interface_declaration",
            "type_alias_declaration",
            "class_declaration",
        )
        or body is None
        or body.type not in ("object_type", "interface_body", "class_body")
    ):
        return None
    fields = []
    for member in body.named_children:
        if member.type not in ("property_signature", "public_field_definition"):
            continue
        name = member.child_by_field_name("name")
        if name is None or name.type not in (
            "property_identifier",
            "string",
        ):
            continue
        text = name.text.decode("utf-8", "replace")
        if name.type == "string":
            text = text[1:-1]
            if "\\" in text:
                continue
        fields.append((text, member.start_point.row + 1))
    return fields


def extract_script_sql(tree, content, file, definitions, references=None):
    """SQL that one JavaScript or TypeScript file passes to a Node driver's
    query method, in a file importing a SQL driver or knex
    (``script-sql``: the receiver's type is not checked), or to TypeORM's
    ``query`` where a scip-typescript index (``references``) resolves the
    method to it (``typeorm-sql``). The text must start with a statement
    verb."""
    root = tree.root_node
    bindings = script_bindings(root, content)
    driver = any(source in SCRIPT_SQL_MODULES for source, _ in bindings.values())
    covered = references is not None and references.covers(file)
    if not driver and not covered:
        return []
    found = []
    for call in _descendants(root, "call_expression"):
        function = call.child_by_field_name("function")
        arguments = call.child_by_field_name("arguments")
        if driver and arguments is not None and arguments.type == "template_string":
            # A tagged template (sql`SELECT ...`, sql.type(schema)`...`): the
            # template is the statement, whatever the tag is named.
            text = _script_sql_text(arguments, content)
            words = re.findall(r"[A-Za-z_]+", _COMMENT_OR_STRING.sub(_blank, text))
            if not _runs_sql(words, text):
                continue
            statement = statement_tables(re.sub(r"\$\d+", "?", text))
            if not statement.names_tables() and PLACEHOLDER in text:
                statement = None
            found.append(
                SqlUse(
                    file,
                    _innermost(definitions, file, call),
                    "script-sql",
                    False,
                    statement,
                    call.start_point.row + 1,
                    call.start_point.column,
                )
            )
            continue
        if (
            function is not None
            and function.type == "await_expression"
            and function.named_children
        ):
            # The TypeScript grammar reads `await db.query<Row>(...)` as a
            # call of `await db.query`: the awaited member is the method.
            function = function.named_children[0]
        if function is None or function.type != "member_expression":
            continue
        name = function.child_by_field_name("property")
        if name is None or _text(name, content) not in SCRIPT_SQL_METHODS:
            continue
        how = "script-sql"
        if covered and _text(name, content) == "query":
            called = references.symbols(
                file, name.start_point.row + 1, name.start_point.column
            )
            if any(TYPEORM_QUERY_SYMBOL.fullmatch(c) for c in called or ()):
                how = "typeorm-sql"
        if how == "script-sql" and not driver:
            continue
        arguments = call.child_by_field_name("arguments")
        first = (
            next((c for c in arguments.named_children if c.type != "comment"), None)
            if arguments is not None
            else None
        )
        text = _script_sql_text(first, content)
        if text is None:
            continue
        words = re.findall(r"[A-Za-z_]+", _COMMENT_OR_STRING.sub(_blank, text))
        if not _runs_sql(words, text):
            continue  # Not a statement that reads, writes or creates tables.
        # Driver parameter markers ($1, ?, :name, @name) never name a table.
        statement = statement_tables(re.sub(r"\$\d+", "?", text))
        if not statement.names_tables() and PLACEHOLDER in text:
            statement = None
        found.append(
            SqlUse(
                file,
                _innermost(definitions, file, call),
                how,
                False,
                statement,
                call.start_point.row + 1,
                call.start_point.column,
            )
        )
    return found


# SQL text anywhere ------------------------------------------------------------
# A string or template the code builds may be run far from where it is
# written: handed to a helper in another file, kept in a constant, sent to
# another service. Whatever runs it, text that is a whole SQL statement
# names the tables it reads and writes.

# The string expressions of each language that may hold SQL text.
_TEXT_NODES = {
    "python": {"string", "concatenated_string", "binary_operator", "call"},
    "script": {"string", "template_string", "binary_expression"},
    "go": {"interpreted_string_literal", "raw_string_literal", "binary_expression"},
}
# Bind markers of drivers ($1, %s, %(name)s, @name) and text the code does
# not fix: none of them names a table, so each reads as a parameter.
_BIND_MARKERS = re.compile(
    r"\$\d+|%(?:\([^)]*\))?s|(?<![@\w])@[A-Za-z_]\w*|" + re.escape(PLACEHOLDER)
)


def _sql_structure():
    from sqlglot import exp

    return (
        exp.Where,
        exp.Join,
        exp.Order,
        exp.Group,
        exp.Limit,
        exp.Star,
        exp.Placeholder,
        exp.Func,
        exp.Dot,
    )


_UNFIXED_NAME = "unfixed_name_part"


def _statement_shaped(tree, upper):
    """Whether a statement sqlglot parsed has the clauses SQL needs and
    prose lacks: a FROM for a query, the inserted rows, the SET of an
    update, the target and condition of a delete, the source of a merge;
    a delete without condition and a truncate only in capitals
    (``upper``)."""
    from sqlglot import exp

    if isinstance(tree, exp.SetOperation):
        return _statement_shaped(tree.left, upper) and _statement_shaped(
            tree.right, upper
        )
    if isinstance(tree, exp.Subquery):
        return _statement_shaped(tree.this, upper)
    if isinstance(tree, exp.Select):
        # A lower-case query must hold more than "select ... from ...", which
        # a sentence can be ("select a file from disk").
        return bool(tree.args.get("from_")) and (
            upper
            or tree.find(*_sql_structure()) is not None
            or any(c.table for c in tree.find_all(exp.Column))
            or len(tree.expressions) > 1
        )
    if isinstance(tree, exp.Insert):
        return bool(tree.args.get("expression"))
    if isinstance(tree, exp.Update):
        return bool(tree.args.get("expressions"))
    if isinstance(tree, exp.Delete):
        # A delete with no condition reads like a sentence ("delete from
        # cache") unless written in capitals.
        return tree.this is not None and (
            upper or any(tree.args.get(k) for k in ("where", "using", "returning"))
        )
    if isinstance(tree, exp.Merge):
        return tree.args.get("using") is not None
    return isinstance(tree, exp.TruncateTable) and upper


def sql_text_statement(text):
    """The Statement of text that is one or more whole SQL statements, or
    None. The text must start with a statement verb written in one case
    (SELECT or select, never the Select of a sentence), every dialect's
    parse is strict (no token reading), and each statement must have the
    clauses that make it SQL rather than prose (``_statement_shaped``)
    and name a table. A line holding only text the code does not fix is
    read as a fragment joined in when the whole text does not parse."""
    masked = _COMMENT_OR_STRING.sub(_blank, text)
    first = re.search(r"[A-Za-z_]+", masked)
    if first is None or not _runs_sql([first.group()], text):
        return None
    verb = first.group()
    if verb != verb.upper() and verb != verb.lower():
        return None
    if verb.lower() == "create":
        # A CREATE TABLE with its column definitions or its query is SQL;
        # "create table rows from ..." is a sentence.
        created = statement_tables(text)
        return created if created.created and _create_shaped(text) else None
    upper = verb == verb.upper()
    statement = _strict_sql_text(text, upper)
    unparsed = statement is _UNPARSED
    if unparsed:
        # A line holding only text the code does not fix is a fragment the
        # code joins in (a join, a filter, a column list): SQL around it
        # reads without it.
        joined = re.sub(rf"(?m)^[ \t]*(?:{re.escape(PLACEHOLDER)}[ \t]*)+$", "", text)
        statement = _strict_sql_text(joined, upper) if joined != text else None
    if unparsed and statement in (None, _UNPARSED) and not _NAME_SLOT.search(text):
        # Text the code joins in may also sit at the end of a line or right
        # after a word or bracket (an optional "AND ..." filter, an "ORDER
        # BY ..." suffix): SQL that reads with every such piece left out
        # names the tables it always reads. Only SQL that does not parse
        # with the pieces as values is read this way, and never when a
        # piece stands where a table's name goes.
        dropped = _strict_sql_text(text.replace(PLACEHOLDER, ""), upper)
        if dropped is not _UNPARSED and dropped is not None:
            statement = dropped
    return None if statement is _UNPARSED else statement



# CREATE TABLE name, then its column list or AS: what follows the name of a
# table in SQL ("create table rows from ..." is a sentence).
_CREATE_SHAPE = re.compile(
    _CREATE_TABLE.pattern + r"\s+[\w.\"`\[\]]+\s*(?:\(|as\b)", re.IGNORECASE
)


def _create_shaped(text):
    """Whether text's first statement is a CREATE TABLE that sqlglot reads
    with column definitions or a query (``AS SELECT``, ``AS TABLE``)."""
    import sqlglot
    from sqlglot import exp
    from sqlglot.errors import SqlglotError

    text = unprefixed(text).split(";")[0]
    if not _CREATE_SHAPE.search(_COMMENT_OR_STRING.sub(_blank, text)):
        return False
    for dialect in SQL_DIALECTS:
        try:
            tree = sqlglot.parse_one(text, read=dialect)
        except (SqlglotError, ValueError, RecursionError):
            continue
        if not isinstance(tree, exp.Create) or tree.kind != "TABLE":
            continue
        schema = tree.this
        if tree.expression is not None or (
            isinstance(schema, exp.Schema)
            and any(isinstance(e, exp.ColumnDef) for e in schema.expressions)
        ):
            return True
    return False


_UNPARSED = object()
# Text the code does not fix standing where a table's name goes.
_NAME_SLOT = re.compile(
    r"\b(?:from|join|into|update|table)\s+" + re.escape(PLACEHOLDER), re.IGNORECASE
)


def _strict_sql_text(text, upper):
    """``sql_text_statement``'s strict read of text whose verb is checked:
    the Statement, None when it is not SQL naming a table, or _UNPARSED
    when no dialect parses it."""
    import sqlglot
    from sqlglot import exp
    from sqlglot.errors import SqlglotError

    # Text the code does not fix inside a name (level${n}) leaves the name
    # unknown; elsewhere it is a value. Bind markers outside quoted SQL
    # text become parameters.
    text = re.sub(
        rf"(?<=\w){re.escape(PLACEHOLDER)}|{re.escape(PLACEHOLDER)}(?=\w)",
        _UNFIXED_NAME,
        text,
    )
    spans = [m.span() for m in _COMMENT_OR_STRING.finditer(text)]
    normalized = _BIND_MARKERS.sub(
        lambda m: m.group() if any(a <= m.start() < b for a, b in spans) else "?",
        text,
    ).replace(PLACEHOLDER, "x")  # text the code does not fix inside a quote
    for dialect in SQL_DIALECTS:
        try:
            trees = [
                t for t in sqlglot.parse(normalized, read=dialect) if t is not None
            ]
        except (SqlglotError, ValueError, RecursionError):
            continue
        if not trees or any(isinstance(t, exp.Command) for t in trees):
            continue
        if not all(_statement_shaped(t, upper) for t in trees):
            return None
        statement = statement_tables(normalized)
        if statement.reader != "sqlglot":
            return None
        statement = replace(
            statement,
            reads=tuple(n for n in statement.reads if _UNFIXED_NAME not in n),
            writes=tuple(n for n in statement.writes if _UNFIXED_NAME not in n),
        )
        if statement.reads or statement.writes or statement.catalogs:
            return statement
        return None
    return _UNPARSED


def _text_of(node, content, language, imports, aliases):
    if language == "python":
        if (
            node.type == "string"
            and node.parent is not None
            and (node.parent.type == "expression_statement")
        ):
            return None  # A docstring or a bare string: nothing runs it.
        return _python_sql_text(node, content, imports, aliases)
    if language == "script":
        return _script_sql_text(node, content)
    return _go_string(node, content)


# A common table expression a text defines ("WITH name AS (", ", name AS (",
# or a fragment that starts "name AS (" to be joined after a WITH).
_CTE_NAME = re.compile(
    r"(?:^\s*|\bwith\s+(?:recursive\s+)?|,\s*)\"?([A-Za-z_]\w*)\"?\s+as\s+"
    r"(?:not\s+)?(?:materialized\s+)?\(",
    re.IGNORECASE,
)


# A string that is the relative path of a SQL file.
_SQL_FILE_PATH = re.compile(r"(?!/)[\w.@+\-/]+\.sql")


def sql_file_paths(text):
    """The relative SQL file paths a string or a Go ``//go:embed``
    directive names: the whole string, or each pattern of the directive
    that names one file."""
    text = text.strip()
    if text.startswith("//go:embed"):
        return [
            word
            for word in text[len("//go:embed") :].split()
            if _SQL_FILE_PATH.fullmatch(word)
        ]
    return [text] if _SQL_FILE_PATH.fullmatch(text) else []


def extract_sql_text(tree, content, file, definitions, language, sql_file=None):
    """SQL statements written as text anywhere in one Python, JavaScript,
    TypeScript or Go file (``sql-text``): each outermost string expression
    (literals, templates, + joins, Python's implicit concatenation,
    f-strings and %/format templates) whose text ``sql_text_statement``
    reads as whole SQL statements naming tables, held by the innermost
    declaration around it. Whether a driver, a helper in another file or
    another service runs the text, it reads and writes those tables. A
    name any text of the file defines as a common table expression is not
    a table there: SQL built from fragments names the other fragment's.

    A string that is the path of a SQL file of the repository (and a Go
    ``//go:embed`` directive naming one) is that file's text, read where
    the path is written: ``sql_file(file, path)`` gives ``(how, text)``
    of the file it names, or None."""
    root = tree.root_node
    if language == "python":
        imports = _python_imports(root, content)
        aliases = _module_aliases(root, content)
    else:
        imports = aliases = {}
    kinds = _TEXT_NODES[language]
    found, ctes = [], set()
    stack = [root]
    while stack:
        node = stack.pop()
        if (
            sql_file is not None
            and language == "go"
            and node.type == "comment"
            and node.next_named_sibling is not None
        ):
            # The variable the directive embeds the file in holds it.
            holder = node.next_named_sibling
            spec = next(
                (c for c in holder.named_children if c.type == "var_spec"), None
            )
            if spec is not None and spec.child_by_field_name("name") is not None:
                holder = spec.child_by_field_name("name")
            for path in sql_file_paths(_text(node, content)):
                read = sql_file(file, path)
                statement = None if read is None else sql_text_statement(read[1])
                if statement is not None:
                    found.append(
                        SqlUse(
                            file,
                            _innermost(definitions, file, holder),
                            read[0],
                            False,
                            statement,
                            node.start_point.row + 1,
                            node.start_point.column,
                        )
                    )
        if node.type in kinds:
            text = _text_of(node, content, language, imports, aliases)
            how = "sql-text"
            if text is not None and sql_file is not None and sql_file_paths(text):
                read = sql_file(file, text.strip())
                how, text = read if read is not None else (how, text)
            if text is not None:
                ctes.update(table_key(m) for m in _CTE_NAME.findall(text))
                statement = sql_text_statement(text)
                if statement is not None:
                    found.append(
                        SqlUse(
                            file,
                            _innermost(definitions, file, node),
                            how,
                            False,
                            statement,
                            node.start_point.row + 1,
                            node.start_point.column,
                        )
                    )
                continue  # The outermost text expression holds its parts.
        stack.extend(reversed(node.named_children))
    kept = []
    for use in found:
        reads = tuple(r for r in use.statement.reads if r not in ctes)
        if (
            reads
            or use.statement.writes
            or use.statement.catalogs
            or use.statement.created
        ):
            kept.append(replace(use, statement=replace(use.statement, reads=reads)))
    return kept


# Kysely query builder ---------------------------------------------------------
KYSELY_MODULE = "kysely"
# Kysely methods whose first argument names tables: (reads, writes).
KYSELY_METHODS = {
    **dict.fromkeys(
        ("insertInto", "replaceInto", "updateTable", "mergeInto"), (False, True)
    ),
    "deleteFrom": (False, True),
    **dict.fromkeys(
        (
            "selectFrom",
            "innerJoin",
            "leftJoin",
            "rightJoin",
            "fullJoin",
            "crossJoin",
            "innerJoinLateral",
            "leftJoinLateral",
        ),
        (True, False),
    ),
}
# Kysely methods that name common table expressions, not tables.
KYSELY_CTE_METHODS = (
    "with",
    "withRecursive",
    "withMaterialized",
    "withNotMaterialized",
)
# The statements a query chain sits in, for common table expression names.
_SCRIPT_STATEMENTS = (
    "expression_statement",
    "return_statement",
    "lexical_declaration",
    "variable_declaration",
    "export_statement",
)


@dataclass(frozen=True)
class KyselyCall:
    """A call of a Kysely table method with literal table names."""

    file: str
    caller_id: str | None
    method: str
    tables: tuple[str, ...]
    line: int  # where the method's name is written (byte column)
    column: int
    # The statement a query's own table method starts, written out as SQL
    # for its columns (``_kysely_statement``); "" when its clauses do not
    # fix them.
    text: str = ""


# Kysely clauses, as the Knex clauses _knex_statement reads that take the
# same arguments: (Kysely method, Knex method).
KYSELY_CLAUSES = {
    "select": "select",
    "where": "where",
    "whereRef": "where",
    "having": "having",
    "orderBy": "orderBy",
    "groupBy": "groupBy",
    "values": "insert",
    "set": "update",
    "returning": "returning",
    "innerJoin": "innerJoin",
    "leftJoin": "leftJoin",
    "rightJoin": "rightJoin",
    "fullJoin": "fullOuterJoin",
}
# Statement methods of the query creator: the table each starts, its kind.
KYSELY_STATEMENTS = {
    "selectFrom": None,
    "insertInto": "insert",
    "replaceInto": "insert",
    "updateTable": "update",
    "deleteFrom": "del",
}


_SCRIPT_WRAPPERS = (
    "await_expression",
    "parenthesized_expression",
    "non_null_expression",
    "as_expression",
)
_SCRIPT_FUNCTIONS = (
    "function_declaration",
    "function_expression",
    "arrow_function",
    "method_definition",
    "generator_function_declaration",
)


def _script_scope(node, kinds=(*_SCRIPT_FUNCTIONS, "program")):
    scope = node.parent
    while scope is not None and scope.type not in kinds:
        scope = scope.parent
    return scope


def _script_holders(expression, content):
    """The expressions past ``expression`` that hold the value it computes
    (JavaScript or TypeScript): each later use of the variable it is
    declared or assigned to (``const q = <expression>``, ``q = ...``) in
    the same function, as the object of a call (``q.where(...)``); and, when
    a function returns it, each call of that function in the file (``f()``,
    or ``this.f()`` in its class)."""
    node = expression
    while node.parent is not None and node.parent.type in _SCRIPT_WRAPPERS:
        node = node.parent
    parent = node.parent
    if parent is None:
        return []
    name = None
    declared = (
        parent.type == "variable_declarator"
        and parent.child_by_field_name("value") == node
    )
    assigned = (
        parent.type == "assignment_expression"
        and parent.child_by_field_name("right") == node
    )
    if declared or assigned:
        name = parent.child_by_field_name("name" if declared else "left")
    if name is not None:
        scope = _script_scope(parent)
        if name.type != "identifier" or scope is None:
            return []
        written = _text(name, content)
        return [
            use
            for use in _descendants(scope, "identifier")
            if use.start_byte >= parent.end_byte
            and _text(use, content) == written
            and use.parent is not None
            and use.parent.type == "member_expression"
            and use.parent.child_by_field_name("object") == use
            and use.parent.parent is not None
            and use.parent.parent.type == "call_expression"
        ]
    function = None
    if parent.type == "return_statement":
        function = _script_scope(parent, _SCRIPT_FUNCTIONS)
    elif parent.type == "arrow_function" and parent.child_by_field_name("body") == node:
        function = parent
    if function is None:
        return []
    label = function.child_by_field_name("name")
    if (
        label is None
        and function.parent is not None
        and function.parent.type == "variable_declarator"
    ):
        label = function.parent.child_by_field_name("name")
    if label is None:
        return []
    called = _text(label, content)
    method = function.type == "method_definition"
    owner = function
    while method and owner is not None and owner.type not in ("class_body", "class"):
        owner = owner.parent
    module = function
    while module.parent is not None:
        module = module.parent
    found = []
    within = owner if method and owner is not None else module
    for call in _descendants(within, "call_expression"):
        callee = call.child_by_field_name("function")
        if callee is None:
            continue
        by_name = (
            not method
            and callee.type == "identifier"
            and _text(callee, content) == called
        )
        on_this = (
            method
            and callee.type == "member_expression"
            and _text(callee.child_by_field_name("object"), content) == "this"
            and _text(callee.child_by_field_name("property"), content) == called
        )
        if by_name or on_this:
            found.append(call)
    return found


def script_method_chain(node, content):
    """(method, call node, held) of the methods called on the value
    ``node`` computes (JavaScript or TypeScript): chained on it (held
    False), and on each expression that holds it after (``_script_holders``;
    held True)."""
    chain, stack, seen = [], [node], set()
    while stack:
        top = stack.pop()
        if top.id in seen or len(seen) > 64:
            continue
        held = top.id != node.id
        seen.add(top.id)
        while True:
            parent = top.parent
            while parent is not None and parent.type in _SCRIPT_WRAPPERS:
                top, parent = parent, parent.parent
            if (
                parent is None
                or parent.type != "member_expression"
                or parent.child_by_field_name("object") != top
                or parent.parent is None
                or parent.parent.type != "call_expression"
                or parent.parent.child_by_field_name("function") != parent
            ):
                break
            top = parent.parent
            chain.append(
                (_text(parent.child_by_field_name("property"), content), top, held)
            )
        stack.extend(reversed(_script_holders(top, content)))
    return chain


def _kysely_statement(node, method, content, mapper=None):
    """The statement a Kysely query chain builds, from the call of its
    statement method (``selectFrom('t')``, ``insertInto``, ``updateTable``,
    ``deleteFrom``) up the chain written on it (and on a variable or a
    function's return holding it), as SQL for its columns:
    its clauses read as the Knex clauses that take the same arguments
    (``KYSELY_CLAUSES``). A clause given a callback or an expression the
    code does not fix (a sub-query, ``eb``) leaves it unwritten ("")."""
    arguments = node.child_by_field_name("arguments")
    first = next((c for c in arguments.named_children if c.type != "comment"), None)
    table = _knex_table_sql(_script_string(first, content) or "")
    if table is None:
        return ""
    calls, later = [], []
    # The chain, and where a variable or a function's return holds it: a
    # clause there that the statement cannot take (one that may not run)
    # is left out rather than the statement.
    for name, call, held in script_method_chain(node, content):
        args_node = call.child_by_field_name("arguments")
        args = [
            c
            for c in (args_node.named_children if args_node is not None else [])
            if c.type != "comment"
        ]
        if name in KYSELY_CLAUSES:
            (later if held else calls).append((KYSELY_CLAUSES[name], args))
        elif not held and (
            name in KYSELY_STATEMENTS or name.startswith(("with", "union"))
        ):
            return ""
    kind = KYSELY_STATEMENTS[method]
    if kind == "del":
        calls.append(("del", []))

    def written(clauses):
        if kind == "update" and not any(m == "update" for m, _ in clauses):
            return ""
        if kind == "insert" and not any(m == "insert" for m, _ in clauses):
            return ""
        return _knex_statement(table, clauses, content, kind is not None, mapper)

    statement = written(calls)
    for clause in later:
        tried = written([*calls, clause])
        if tried:
            calls.append(clause)
            statement = tried
    return statement


def _kysely_names(argument, content):
    """Table names of a Kysely table argument: a string literal (``'t as
    x'``) or an array of them; None when any is not a literal."""
    items = [argument]
    if argument.type == "array":
        items = argument.named_children
    names = []
    for item in items:
        text = _script_string(item, content)
        if text is None:
            return None
        name = _knex_table(text)
        if name is None:
            return None
        names.append(name)
    return tuple(names) or None


def extract_kysely(tree, content, file, definitions, mapper=None):
    """Calls ``x.m('t', ...)`` of a method Kysely names tables with
    (``KYSELY_METHODS``) whose first argument is a string literal (alias
    dropped) or an array of them. A table read (``selectFrom``, joins)
    that a ``with``/``withRecursive`` in the same statement declares as a
    common table expression is left out, outside that CTE's own body. The receiver is not checked here: the caller keeps a call only
    where a SCIP index resolves the method to Kysely's own, or, in a file
    no index covers, where the file imports ``kysely``."""
    if b"selectFrom" not in content and not any(
        m.encode() in content for m in KYSELY_METHODS
    ):
        return []
    calls, ctes = [], defaultdict(list)
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        stack.extend(node.named_children)
        if node.type != "call_expression":
            continue
        function = node.child_by_field_name("function")
        arguments = node.child_by_field_name("arguments")
        if (
            function is None
            or function.type != "member_expression"
            or arguments is None
        ):
            continue
        name = function.child_by_field_name("property")
        method = _text(name, content)
        first = next((c for c in arguments.named_children if c.type != "comment"), None)
        if first is None:
            continue
        statement = node
        while statement.parent is not None and statement.type not in _SCRIPT_STATEMENTS:
            statement = statement.parent
        if method in KYSELY_CTE_METHODS:
            text = _script_string(first, content)
            if text is None and first.type == "arrow_function":
                # with((cte) => cte('name').materialized(), ...)
                inner = [first.child_by_field_name("body")]
                while inner and text is None:
                    item = inner.pop()
                    if item is None:
                        continue
                    if item.type == "call_expression":
                        callee = item.child_by_field_name("function")
                        args = item.child_by_field_name("arguments")
                        if callee is not None and callee.type == "identifier" and args:
                            text = next(
                                (
                                    _script_string(a, content)
                                    for a in args.named_children
                                    if a.type == "string"
                                ),
                                None,
                            )
                    inner.extend(item.named_children)
            if text:
                ctes[None].append(
                    (
                        text.split("(", 1)[0].strip(),
                        statement.start_byte,
                        statement.end_byte,
                        arguments.start_byte,
                        # A recursive CTE's body names the CTE itself.
                        arguments.start_byte
                        if method == "withRecursive"
                        else arguments.end_byte,
                    )
                )
            continue
        if method not in KYSELY_METHODS:
            continue
        tables = _kysely_names(first, content)
        if tables is None:
            continue
        calls.append(
            (
                node.start_byte,
                KyselyCall(
                    file,
                    _innermost(definitions, file, node),
                    method,
                    tuple(_knex_mapped(t, mapper) for t in tables),
                    name.start_point.row + 1,
                    name.start_point.column,
                    (
                        _kysely_statement(node, method, content, mapper)
                        if method in KYSELY_STATEMENTS
                        else ""
                    ),
                ),
            )
        )
    found = []
    for start, call in calls:
        reads, _ = KYSELY_METHODS[call.method]
        # A write names a table (SQL writes no CTE), and so does a read in
        # the CTE's own (non-recursive) body.
        tables = tuple(
            t
            for t in call.tables
            if not reads
            or not any(
                name == t and first <= start < last and not (begin <= start < end)
                for name, first, last, begin, end in ctes[None]
            )
        )
        if tables:
            found.append(replace(call, tables=tables))
    return found


def extract_kysely_schema(tree, content, file, mapper=None):
    """[(line, SQL text, column lines)] of the Kysely schema builder chains
    of a migration file, as extract_knex_schema gives them: ``x.schema
    .createTable('t').addColumn('c', ...)``, ``alterTable('t')`` with
    ``addColumn``, ``dropColumn``, ``renameColumn`` and ``renameTo``, and
    ``dropTable('t')``; a chain inside the migration's ``down`` is left
    out, and so is a table name that is not a string literal. Names are
    written as the configured CamelCasePlugin (``mapper``) writes them."""
    if b"schema" not in content or not imports_kysely(content):
        return []

    def in_down(node):
        while node is not None:
            name = None
            if node.type in ("function_declaration", "method_definition", "pair"):
                name = node.child_by_field_name("name") or node.child_by_field_name(
                    "key"
                )
            elif node.type == "variable_declarator":
                name = node.child_by_field_name("name")
            if name is not None and _text(name, content).strip("'\"") == "down":
                return True
            node = node.parent
        return False

    def string(node):
        text = _script_string(_unwrap(node), content) if node is not None else None
        if text is None or not re.fullmatch(r"[A-Za-z_][\w.]*", text.strip()):
            return None
        return _knex_mapped(text.strip().rsplit(".", 1)[-1], mapper)

    def arguments_of(call):
        node = call.child_by_field_name("arguments")
        return [
            c
            for c in (node.named_children if node is not None else [])
            if c.type != "comment"
        ]

    statements = []
    for call in _descendants(tree.root_node, "call_expression"):
        function = _unwrap(call.child_by_field_name("function"))
        if function is None or function.type != "member_expression":
            continue
        op = _text(function.child_by_field_name("property"), content)
        if op not in ("createTable", "alterTable", "dropTable"):
            continue
        schema = _unwrap(function.child_by_field_name("object"))
        while (
            schema is not None
            and schema.type == "call_expression"
            and _unwrap(schema.child_by_field_name("function")).type
            == "member_expression"
            and _text(
                _unwrap(schema.child_by_field_name("function")).child_by_field_name(
                    "property"
                ),
                content,
            )
            == "withSchema"
        ):
            schema = _unwrap(
                _unwrap(schema.child_by_field_name("function")).child_by_field_name(
                    "object"
                )
            )
        if (
            schema is None
            or schema.type != "member_expression"
            or _text(schema.child_by_field_name("property"), content) != "schema"
            or in_down(call)
        ):
            continue
        args = arguments_of(call)
        table = string(args[0]) if args else None
        if table is None:
            continue
        line = call.start_point.row + 1
        if op == "dropTable":
            statements.append((line, f"DROP TABLE {table};", ()))
            continue
        # The chain written on the builder: its column calls, in order.
        added, changes, top = [], [], call
        while True:
            parent = top.parent
            if (
                parent is None
                or parent.type != "member_expression"
                or parent.parent is None
                or parent.parent.type != "call_expression"
            ):
                break
            method = _text(parent.child_by_field_name("property"), content)
            outer = parent.parent
            margs = arguments_of(outer)
            at = outer.start_point.row + 1
            if parent.child_by_field_name("property") is not None:
                at = parent.child_by_field_name("property").start_point.row + 1
            column = string(margs[0]) if margs else None
            if method == "addColumn" and column:
                added.append((at, column))
            elif method == "dropColumn" and column:
                changes.append((at, f"ALTER TABLE {table} DROP COLUMN {column};"))
            elif method == "renameColumn" and column and len(margs) > 1:
                to = string(margs[1])
                if to:
                    changes.append(
                        (at, f"ALTER TABLE {table} RENAME COLUMN {column} TO {to};")
                    )
            elif method == "renameTo" and column:
                changes.append((at, f"ALTER TABLE {table} RENAME TO {column};"))
            top = outer
        if op == "createTable":
            body = list({c: (a, c) for a, c in added}.values())
            if body:
                statements.append(
                    (
                        line,
                        f"CREATE TABLE {table} (\n"
                        + ",\n".join(f"  {c} TEXT" for _, c in body)
                        + "\n);",
                        tuple(a for a, _ in body),
                    )
                )
        else:
            for at, column in added:
                statements.append(
                    (at, f"ALTER TABLE {table} ADD COLUMN {column} TEXT;", ())
                )
        statements.extend((at, text, ()) for at, text in changes)
    return statements

def imports_kysely(content):
    """Whether a script imports the kysely package (or one of its paths)."""
    return bool(
        re.search(rb"""(?:from|require\()\s*['"]kysely(?:/[^'"]*)?['"]""", content)
    )


# The comment naming the query that follows it in a SQL file of named
# queries: "-- name: get_user" (aiosql, sqlc, yesql), "-- :name get-user"
# (HugSQL, PugSQL); the rest of the line (:one, :many, :? :*) is the
# library's result mode.
_QUERY_NAME = re.compile(
    r"^[ \t]*--[ \t]*:?name(?:[ \t]*:[ \t]*|[ \t]+)([A-Za-z_][\w.\-]*)", re.M
)
_QUERY_VERBS = frozenset({"SELECT", "INSERT", "UPDATE", "DELETE", "WITH", "MERGE"})


@dataclass(frozen=True)
class SqlFileQuery:
    """A statement of a SQL file that reads or writes data, with the name the
    file gives it (None in a file of unnamed statements)."""

    file: str
    name: str | None
    line: int
    statement: Statement


def extract_sql_queries(file, content: bytes):
    """The queries of a SQL file: each SELECT, INSERT, UPDATE, DELETE, MERGE
    or WITH statement and the tables ``statement_tables`` reads it to use.
    In a file of named queries (a ``-- name:`` comment before each), each
    statement carries the name of the comment above it; a query library
    loads such a file and gives code one function per name. None when the
    file is not UTF-8 or no dialect tokenizes it."""
    split = _ddl_statements(content)
    if split is None:
        return None
    text, statements = split
    names = [(m.start(), m.group(1)) for m in _QUERY_NAME.finditer(text)]
    # Query libraries split a file at its name comments, so a query needs
    # no semicolon: a statement is cut where a name comment falls in it.
    parts = []
    for statement in statements:
        part = []
        for token in statement:
            if part and any(part[-1].end < at < token.start for at, _ in names):
                parts.append(part)
                part = []
            part.append(token)
        parts.append(part)
    found = []
    for statement in parts:
        if not statement or statement[0].text.upper() not in _QUERY_VERBS:
            continue
        start, end = statement[0].start, statement[-1].end + 1
        name = None
        for at, written in names:
            if at > start:
                break
            name = written
        found.append(
            SqlFileQuery(
                file,
                name,
                text.count("\n", 0, start) + 1,
                statement_tables(text[start:end]),
            )
        )
    return found


# Query libraries ---------------------------------------------------------------
# aiosql and PugSQL load SQL files of named queries and give code one
# attribute per name: ``queries = aiosql.from_path(path, "asyncpg")`` then
# ``queries.get_user(conn, ...)`` runs the query named get-user (aiosql
# turns hyphens into underscores; a subdirectory of a loaded directory is a
# namespace, ``queries.users.get_user``). PugSQL: ``pugsql.module(path)``.
# The loader's first argument (or its keyword) is the path, evaluated from
# ``__file__``, string literals, Path(), .parent, the / operator, os.path
# calls and the module constants (own or imported) these name.
QUERY_LOADERS = {"aiosql.from_path": "sql_path", "pugsql.module": "sqlpath"}
_PATH_IDENTITY = frozenset(
    {"os.path.abspath", "os.path.realpath", "os.path.normpath", "str", "os.fspath"}
)
_PATH_METHODS = frozenset({"resolve", "absolute"})
_PATH_JOINS = frozenset({"os.path.join", "pathlib.Path", "pathlib.PurePath"})


def _dotted(node, content, imports, aliases):
    """The dotted origin a name or attribute chain names through a module's
    imports (``aiosql.from_path`` for ``from aiosql import from_path``)."""
    parts = []
    while node is not None and node.type == "attribute":
        parts.append(_text(node.child_by_field_name("attribute"), content))
        node = node.child_by_field_name("object")
    if node is None or node.type != "identifier":
        return None
    head = _text(node, content)
    head = imports.get(head) or aliases.get(head) or head
    return ".".join([head, *reversed(parts)])


@dataclass(frozen=True)
class _PythonModule:
    file: str
    content: bytes
    imports: dict
    aliases: dict
    constants: dict  # module-level name -> value node


def python_module(file, content, tree):
    root = tree.root_node
    return _PythonModule(
        file,
        content,
        _python_imports(root, content),
        _module_aliases(root, content),
        dict(_assignments(root, content)),
    )


def _path_value(node, module, resolve, depth=0):
    """("file" | "relative", path) of an expression building a path: from
    ``__file__`` (relative to the repository) or from a literal (relative to
    the working directory); None when the expression is not one of these.
    ``resolve(module, name)`` is the (module, value node) of a name
    imported from another analysed module, else None."""
    if node is None or depth > 16:
        return None
    content = module.content

    def again(child, where=module):
        return _path_value(child, where, resolve, depth + 1)

    def join(values):
        if not values or any(v is None for v in values):
            return None
        if any(v[0] == "file" for v in values[1:]):
            return None
        kind, path = values[0]
        for _, more in values[1:]:
            path = posixpath.join(path, more) if path else more
        return kind, path

    if node.type == "parenthesized_expression" and node.named_children:
        return again(node.named_children[0])
    if node.type == "identifier":
        name = _text(node, content)
        if name == "__file__":
            return "file", module.file
        if name in module.constants:
            return again(module.constants[name])
        found = resolve(module, name)
        return again(found[1], found[0]) if found else None
    text = _string(node, content)
    if text is not None:
        return "relative", text
    if node.type == "binary_operator":
        if _text(node.child_by_field_name("operator"), content) != "/":
            return None
        return join(
            [
                again(node.child_by_field_name("left")),
                again(node.child_by_field_name("right")),
            ]
        )
    if node.type == "attribute":
        if _text(node.child_by_field_name("attribute"), content) != "parent":
            return None
        found = again(node.child_by_field_name("object"))
        return found and (found[0], posixpath.dirname(found[1]))
    if node.type != "call":
        return None
    function = node.child_by_field_name("function")
    arguments = node.child_by_field_name("arguments")
    given = [
        c
        for c in (arguments.named_children if arguments is not None else ())
        if c.type != "comment"
    ]
    if any(
        a.type in ("keyword_argument", "list_splat", "dictionary_splat") for a in given
    ):
        return None
    if function.type == "attribute" and (
        _text(function.child_by_field_name("attribute"), content) in _PATH_METHODS
    ):
        return again(function.child_by_field_name("object"))
    name = _dotted(function, content, module.imports, module.aliases)
    if name in _PATH_IDENTITY and len(given) == 1:
        return again(given[0])
    if name == "os.path.dirname" and len(given) == 1:
        found = again(given[0])
        return found and (found[0], posixpath.dirname(found[1]))
    if name in _PATH_JOINS:
        return join([again(a) for a in given])
    return None


@dataclass(frozen=True)
class QueryLoader:
    """``target = aiosql.from_path(path)`` (or a PugSQL module): the name or
    ``self.name`` it is assigned to, the byte span it is visible in (the
    function for a local, the class for ``self.name``, None for a module
    name), and its path: ("file" | "relative", repository-relative path)."""

    file: str
    target: str
    scope: tuple | None
    path: tuple


def _enclosing(node, kinds):
    node = node.parent
    while node is not None and node.type not in kinds:
        node = node.parent
    return node


def _local_constants(function, content):
    """{name: value node} of the names a function assigns exactly once (in
    its own body, not in nested functions or classes)."""
    values, counts = {}, Counter()
    stack = [function.child_by_field_name("body")]
    while stack:
        node = stack.pop()
        if node is None or node.type in ("function_definition", "class_definition"):
            continue
        stack.extend(node.named_children)
        if node.type == "assignment":
            left = node.child_by_field_name("left")
            if left is not None and left.type == "identifier":
                name = _text(left, content)
                counts[name] += 1
                values[name] = node.child_by_field_name("right")
    return {n: v for n, v in values.items() if counts[n] == 1 and v is not None}


def extract_query_loaders(tree, content, module, resolve):
    """The query loaders one Python module assigns (``module``: its
    ``python_module``; ``resolve`` as for ``_path_value``)."""
    found = []
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        stack.extend(node.named_children)
        if node.type != "assignment":
            continue
        left, value = (
            node.child_by_field_name("left"),
            node.child_by_field_name("right"),
        )
        if value is None or value.type != "call":
            continue
        loader = _dotted(
            value.child_by_field_name("function"),
            content,
            module.imports,
            module.aliases,
        )
        if loader not in QUERY_LOADERS:
            continue
        function = _enclosing(node, ("function_definition", "class_definition"))
        visible = module
        if function is not None and function.type == "function_definition":
            visible = replace(
                module,
                constants={**module.constants, **_local_constants(function, content)},
            )
        if left.type == "identifier":
            if function is not None and function.type == "class_definition":
                continue  # a class attribute
            scope = function
        elif (
            left.type == "attribute"
            and left.child_by_field_name("object").type == "identifier"
            and function is not None
            and function.type == "function_definition"
        ):
            scope = _enclosing(function, ("class_definition",))
            if scope is None:
                continue
        else:
            continue
        arguments = [
            c
            for c in value.child_by_field_name("arguments").named_children
            if c.type != "comment"
        ]
        given = _keyword_arguments(value, content).get(QUERY_LOADERS[loader])
        if given is None and arguments and arguments[0].type != "keyword_argument":
            given = arguments[0]
        path = _path_value(given, visible, resolve)
        if path is None or posixpath.isabs(path[1]):
            continue
        normal = posixpath.normpath(path[1])
        if normal == ".." or normal.startswith("../"):
            continue
        found.append(
            QueryLoader(
                module.file,
                _text(left, content),
                None if scope is None else (scope.start_byte, scope.end_byte),
                (path[0], "" if normal == "." else normal),
            )
        )
    return found


def loaded_queries(loader, queries):
    """{dotted attribute name: SqlFileQuery} a loader gives code, from the
    named queries of the SQL files (``queries``) its path holds."""
    kind, path = loader.path
    if kind == "file":
        bases = [path]
    else:
        # A literal path is relative to the working directory: the loading
        # module's directory or one of its ancestors.
        directory, bases = posixpath.dirname(loader.file), []
        while True:
            bases.append(posixpath.join(directory, path) if directory else path)
            if not directory:
                break
            directory = posixpath.dirname(directory)
    for base in bases:
        base = posixpath.normpath(base) if base else ""
        base = "" if base == "." else base
        found = {}
        for query in queries:
            if query.name is None:
                continue
            if query.file == base:
                namespace = []
            elif base == "" or query.file.startswith(base + "/"):
                inside = query.file[len(base) + 1 :] if base else query.file
                namespace = inside.split("/")[:-1]
            else:
                continue
            found[".".join([*namespace, query.name.replace("-", "_")])] = query
        if found:
            return found
    return {}


def extract_query_library_calls(tree, content, file, definitions, loaders, files):
    """SqlUse (how "query-library-call") of each ``x.name`` (called or not)
    of one Python module whose ``x`` is a query loader visible there:
    ``loaders`` is {file: [(QueryLoader, {name: SqlFileQuery})]}; a module
    name is visible in modules importing it from its module (``files``: the
    analysed Python files)."""
    from deepthought.analysis.tools.service_contracts.routes.web import (
        _python_module_file,
    )

    root = tree.root_node
    visible = list(loaders.get(file, ()))
    for name, origin in _python_imports(root, content).items():
        module, _, imported = origin.rpartition(".")
        defining = _python_module_file(file, module, files) if module else None
        for loader, methods in loaders.get(defining, ()):
            if loader.scope is None and loader.target == imported:
                visible.append((replace(loader, target=name, scope=None), methods))
    if not visible:
        return []
    found = []
    stack = [root]
    while stack:
        node = stack.pop()
        stack.extend(reversed(node.named_children))
        if node.type != "attribute":
            continue
        parts, head = [], node
        while head.type == "attribute":
            parts.append(_text(head.child_by_field_name("attribute"), content))
            head = head.child_by_field_name("object")
        if head.type != "identifier":
            continue
        chain = [_text(head, content), *reversed(parts)]
        for loader, methods in visible:
            target = loader.target.split(".")
            if chain[: len(target)] != target or (
                loader.scope is not None
                and not loader.scope[0] <= node.start_byte < loader.scope[1]
            ):
                continue
            query = methods.get(".".join(chain[len(target) :]))
            if query is not None:
                found.append(
                    SqlUse(
                        file,
                        _innermost(definitions, file, node),
                        "query-library-call",
                        False,
                        query.statement,
                        node.start_point.row + 1,
                        node.start_point.column,
                    )
                )
                break
    return found


# Go query tables ---------------------------------------------------------------
# A query loader can fill a struct with the named queries of SQL files: each
# field's tag names the query it holds (``GetUser *sqlx.Stmt `query:"get-user"```)
# and code runs the query through the field (``q.GetUser.Get(...)``). The tag
# key is the loader's own, so any key counts; a struct is a query table only
# when at least two of its fields name distinct queries of the repository.
_GO_TAG_VALUE = re.compile(r'(?:^|\s)[\w.-]+:"([^"]*)"')


def _nodes(root):
    stack = [root]
    while stack:
        node = stack.pop()
        yield node
        stack.extend(reversed(node.named_children))


def _nearest_query(file, candidates):
    """The one query of ``candidates`` whose SQL file is nearest the Go
    ``file``: under its directory, else under the closest ancestor directory
    that holds any, the shallowest there (each package of an app may load
    its own queries file, with names other packages reuse); None when that
    level holds several."""
    directory = posixpath.dirname(file)
    while True:
        level = [q for q in candidates if _under(q.file, directory)]
        if level:
            closest = min(q.file.count("/") for q in level)
            nearest = [q for q in level if q.file.count("/") == closest]
            return nearest[0] if len(nearest) == 1 else None
        if not directory:
            return None
        directory = posixpath.dirname(directory)


def _under(path, directory):
    return not directory or path.startswith(directory + "/")


def go_query_fields(tree, content, file, queries):
    """{(file, line, column) of a field name: SqlFileQuery} for the fields of
    one Go file's structs whose tag names a named query: ``queries`` is
    {name: [SqlFileQuery]} of the repository's named queries; a name several
    SQL files give is the one nearest the struct (``_nearest_query``)."""
    found = {}
    for node in _nodes(tree.root_node):
        if node.type != "field_declaration_list":
            continue
        fields = {}
        for field in node.named_children:
            if field.type != "field_declaration":
                continue
            tag = field.child_by_field_name("tag")
            if tag is None:
                continue
            written = _text(tag, content).strip("`")
            names = {
                m.group(1).split(",", 1)[0] for m in _GO_TAG_VALUE.finditer(written)
            }
            bound = {
                id(q): q
                for q in (
                    _nearest_query(file, queries[n]) for n in names if n in queries
                )
                if q is not None
            }
            if len(bound) != 1:
                continue
            for name in field.children_by_field_name("name"):
                fields[(file, name.start_point.row + 1, name.start_point.column)] = (
                    next(iter(bound.values()))
                )
        if len({id(q) for q in fields.values()}) >= 2:
            found.update(fields)
    return found


def extract_go_query_field_uses(tree, content, file, definitions, fields, sites):
    """SqlUse (how "query-field") of each selector of one Go file that the
    index resolves to a field of a query table (``go_query_fields``):
    ``sites(file, line, column)`` gives the definition sites of what is
    referenced there."""
    found = []
    for node in _nodes(tree.root_node):
        if node.type != "selector_expression":
            continue
        field = node.child_by_field_name("field")
        if field is None:
            continue
        line, column = field.start_point.row + 1, field.start_point.column
        defined = {tuple(s)[:3] for s in sites(file, line, column) or ()}
        queries = {id(fields[s]): fields[s] for s in defined if s in fields}
        if len(queries) != 1:
            continue
        query = next(iter(queries.values()))
        found.append(
            SqlUse(
                file,
                _innermost(definitions, file, node),
                "query-field",
                False,
                query.statement,
                line,
                column,
            )
        )
    return found


# Alembic migrations ------------------------------------------------------------
# Alembic (SQLAlchemy's migration tool) writes each revision as a Python
# module whose upgrade() calls alembic.op: these build the schema as SQL
# migration files do.
_ALEMBIC_CREATE = "create_table"
_ALEMBIC_COLUMN_TYPES = frozenset({"Column"})


@dataclass(frozen=True)
class AlembicRevision:
    """One Alembic revision module: its ``revision`` and ``down_revision``
    ids (a tuple for a merge), and the tables (Ddl, reader "alembic") and
    changes its upgrade() makes, in the order SQL replay reads them."""

    file: str
    revision: str | None
    down_revisions: tuple
    tables: tuple
    changes: tuple
    keys: tuple = ()


def _alembic_ids(node, content):
    if node is None:
        return ()
    if node.type == "none":
        return ()
    text = _string(node, content)
    if text is not None:
        return (text,)
    if node.type in ("tuple", "list"):
        found = tuple(_string(c, content) for c in node.named_children)
        return tuple(f for f in found if f)
    return ()


def extract_alembic(tree, content, file):
    """The AlembicRevision of a Python module that imports alembic's ``op``
    and declares a ``revision``; None otherwise. Only the operations
    upgrade() runs are read (directly, or through functions of the module
    it calls): create_table (with its Column arguments), drop_table,
    rename_table, add_column, drop_column and alter_column's
    new_column_name; foreign keys (``keys``) from create_table's
    ``Column(..., ForeignKey("t.c"))`` and ``ForeignKeyConstraint`` arguments
    and create_foreign_key, and drop_constraint as a key drop. downgrade()
    undoes the revision and is not read."""
    root = tree.root_node
    imports = _python_imports(root, content)
    op_names = {local for local, origin in imports.items() if origin == "alembic.op"}
    if not op_names:
        return None
    revision, down = None, ()
    functions = {}
    for node in root.named_children:
        if node.type == "decorated_definition":
            node = node.child_by_field_name("definition") or node
        if node.type == "function_definition":
            functions[_text(node.child_by_field_name("name"), content)] = node
        elif node.type == "expression_statement" and node.named_children:
            statement = node.named_children[0]
            if statement.type != "assignment":
                continue
            left = statement.child_by_field_name("left")
            right = statement.child_by_field_name("right")
            if left is None or left.type not in ("identifier",):
                continue
            name = _text(left, content)
            if name == "revision":
                found = _alembic_ids(right, content)
                revision = found[0] if found else None
            elif name == "down_revision":
                down = _alembic_ids(right, content)
    if revision is None or "upgrade" not in functions:
        return None
    reached, queue = [], ["upgrade"]
    while queue:
        name = queue.pop(0)
        if name in reached or name not in functions or name == "downgrade":
            continue
        reached.append(name)
        for call in _descendants(functions[name], "call"):
            callee = call.child_by_field_name("function")
            if callee is not None and callee.type == "identifier":
                queue.append(_text(callee, content))
    tables, changes, keys = [], [], []

    def arguments(call):
        node = call.child_by_field_name("arguments")
        positional, keywords = [], {}
        for child in node.named_children if node is not None else ():
            if child.type == "keyword_argument":
                keywords[_text(child.child_by_field_name("name"), content)] = (
                    child.child_by_field_name("value")
                )
            elif child.type not in ("comment", "list_splat", "dictionary_splat"):
                positional.append(child)
        return positional, keywords

    def column_name(node):
        """The name a ``Column("name", ...)`` call declares, or None."""
        if node is None or node.type != "call":
            return None
        callee = node.child_by_field_name("function")
        last = (
            callee.child_by_field_name("attribute")
            if callee.type == "attribute"
            else callee
        )
        if last is None or _text(last, content) not in _ALEMBIC_COLUMN_TYPES:
            return None
        positional, keywords = arguments(node)
        first = positional[0] if positional else keywords.get("name")
        return _string(first, content)

    def called(node):
        """The last name of a call's callee (``sa.ForeignKey`` -> ForeignKey)."""
        if node is None or node.type != "call":
            return None
        callee = node.child_by_field_name("function")
        last = (
            callee.child_by_field_name("attribute")
            if callee.type == "attribute"
            else callee
        )
        return _text(last, content) if last is not None else None

    def strings(node):
        """The texts of a list or tuple of string literals, or None."""
        if node is None or node.type not in ("list", "tuple"):
            return None
        found = [_string(c, content) for c in node.named_children]
        return None if not found or None in found else tuple(found)

    def target(texts):
        """(table, columns) of ``"table.column"`` targets of one table."""
        parts = [t.rsplit(".", 1) for t in texts]
        if any(len(p) != 2 for p in parts) or len({p[0] for p in parts}) != 1:
            return None
        return parts[0][0].rsplit(".", 1)[-1].lower(), tuple(p[1] for p in parts)

    def on_delete(keywords):
        value = _string(keywords.get("ondelete"), content)
        return value.upper() if value else None

    def table_keys(table, line, items):
        """Keys of a create_table's Column(..., ForeignKey("t.c")) and
        ForeignKeyConstraint(["c"], ["t.c"]) arguments."""
        for item in items:
            kind = called(item)
            positional, keywords = arguments(item) if kind else ((), {})
            if kind in _ALEMBIC_COLUMN_TYPES:
                named = column_name(item)
                for given in (*positional, *keywords.values()):
                    if called(given) != "ForeignKey":
                        continue
                    inner, options = arguments(given)
                    text = _string(inner[0], content) if inner else None
                    found = target((text,)) if text else None
                    if named and found:
                        keys.append(
                            ForeignKey(
                                file,
                                item.start_point.row + 1,
                                table,
                                found[0],
                                (named,),
                                found[1],
                                on_delete(options),
                                _string(options.get("name"), content),
                            )
                        )
            elif kind == "ForeignKeyConstraint" and len(positional) > 1:
                local, remote = strings(positional[0]), strings(positional[1])
                found = target(remote) if remote else None
                if local and found and len(local) == len(found[1]):
                    keys.append(
                        ForeignKey(
                            file,
                            item.start_point.row + 1,
                            table,
                            found[0],
                            local,
                            found[1],
                            on_delete(keywords),
                            _string(keywords.get("name"), content),
                        )
                    )

    for name in reached:
        for call in _descendants(functions[name], "call"):
            callee = call.child_by_field_name("function")
            if callee is None or callee.type != "attribute":
                continue
            owner = callee.child_by_field_name("object")
            if owner is None or owner.type != "identifier":
                continue
            if _text(owner, content) not in op_names:
                continue
            method = _text(callee.child_by_field_name("attribute"), content)
            positional, keywords = arguments(call)
            line = call.start_point.row + 1
            if method == "create_foreign_key" and len(positional) > 4:
                # (name, source table, referent table, local, remote)
                source = _string(positional[1], content)
                referent = _string(positional[2], content)
                local, remote = strings(positional[3]), strings(positional[4])
                if source and referent and local and remote:
                    keys.append(
                        ForeignKey(
                            file,
                            line,
                            source.lower(),
                            referent.lower(),
                            local,
                            remote,
                            on_delete(keywords),
                            _string(positional[0], content),
                        )
                    )
                continue
            if method == "drop_constraint" and len(positional) > 1:
                kind = _string(keywords.get("type_"), content)
                named = _string(positional[0], content)
                source = _string(positional[1], content)
                if named and source and kind in (None, "foreignkey"):
                    changes.append(ForeignKeyDrop(file, line, source.lower(), named))
                continue
            first = _string(positional[0], content) if positional else None
            if first is None:
                first = _string(keywords.get("table_name"), content)
            if first is None:
                continue
            table = first.lower()
            schema = _string(keywords.get("schema"), content)
            if method == _ALEMBIC_CREATE:
                columns, complete = [], True
                for item in positional[1:]:
                    named = column_name(item)
                    if named is not None:
                        columns.append((named, file, item.start_point.row + 1))
                    elif item.type in ("list_splat", "call", "identifier"):
                        # A column built elsewhere (*timestamps()) or a
                        # constraint: columns from a call that is no Column
                        # may be columns.
                        if item.type != "call" or not _text(
                            item.child_by_field_name("function"), content
                        ).endswith("Constraint"):
                            complete = False
                node = call.child_by_field_name("arguments")
                if node is not None and any(
                    c.type == "list_splat" for c in node.named_children
                ):
                    complete = False
                tables.append(
                    Ddl(
                        file,
                        line,
                        first,
                        schema,
                        "alembic",
                        tuple(columns),
                        complete,
                    )
                )
                table_keys(table, line, positional[1:])
            elif method == "drop_table":
                changes.append(ForeignKeyDrop(file, line, table))
            elif method == "rename_table" and len(positional) > 1:
                new = _string(positional[1], content)
                if new:
                    changes.append(TableRename(file, line, table, new.lower()))
            elif method == "add_column" and len(positional) > 1:
                named = column_name(positional[1])
                if named:
                    changes.append(ColumnChange(file, line, table, "add", named))
            elif method == "drop_column" and len(positional) > 1:
                named = _string(positional[1], content)
                if named:
                    changes.append(ColumnChange(file, line, table, "drop", named))
            elif method == "alter_column" and len(positional) > 1:
                named = _string(positional[1], content)
                new = _string(keywords.get("new_column_name"), content)
                if named and new:
                    changes.append(
                        ColumnChange(file, line, table, "rename", named, new)
                    )
    return AlembicRevision(
        file, revision, down, tuple(tables), tuple(changes), tuple(keys)
    )


def alembic_order(revisions):
    """``revisions`` (AlembicRevisions) in the order Alembic applies them:
    each after the revisions it revises, ties by file name."""
    by_id = {r.revision: r for r in revisions}
    done, ordered = set(), []

    def visit(revision, path=()):
        if revision.revision in done or revision.revision in path:
            return
        for parent in revision.down_revisions:
            if parent in by_id:
                visit(by_id[parent], (*path, revision.revision))
        done.add(revision.revision)
        ordered.append(revision)

    for revision in sorted(revisions, key=lambda r: r.file):
        visit(revision)
    return ordered
