"""The fields and methods Go template files read.

gofacts follows each ``Execute`` and ``ExecuteTemplate`` call of
html/template and text/template back to the template it names (constant
names, through the module's own functions that pass the name and the data
on) and to the files the template was parsed from (``ParseFiles``,
``ParseGlob`` and ``ParseFS`` patterns). It walks each such template's parse
tree with the type the call hands it as its dot: ``.Field`` and ``.Method``
chains, ``with`` and ``range`` (which change the dot), variables, and the
templates it calls with their own dot. Each member it names is reported with
the file and line that declare it (``template_read``).

Each call running a template is reported too, with every template file the
run enters (``template_execute``): the call naming the template
(``ExecuteTemplate``) or handing it its data (``Execute``), outermost through
the module's functions that pass the name and the data on.

Here each read binds to the declaration of the graph: a field the SCIP index
defines on a type at that line, or a method the parser declares there; and
each call to the function or method around it.
"""

from dataclasses import dataclass

from deepthought.core.tools.evidence import EvidenceRule, register_rule

from . import types_implements

GO_TEMPLATE_READ_RULE = register_rule(
    EvidenceRule(
        "gofacts.go-template-read",
        "resolved",
        "The template reads this field or method at this line: the Go type "
        "checker gives the type of the data the repository's code hands an "
        "Execute or ExecuteTemplate call of html/template or text/template "
        "naming the template (through the module's own functions passing "
        "the name and the data on), and the template's parse tree, walked "
        "with that type as its dot (with, range, variables and the "
        "templates it calls with their own dot), names the member declared "
        "at the field's or method's line.",
    )
)
GO_TEMPLATE_EXECUTE_RULE = register_rule(
    EvidenceRule(
        "gofacts.go-template-execute",
        "resolved",
        "This call runs the template file: the Go type checker resolves an "
        "Execute or ExecuteTemplate call of html/template or text/template "
        "to the template it names (a constant name, through the module's own "
        "functions passing it on) and to the files the template was parsed "
        "from (constant ParseFiles, ParseGlob or ParseFS patterns, or the "
        "file names handed to the module function building it); the file "
        "holds that template or one the template calls.",
    )
)


@dataclass(frozen=True)
class TemplateRead:
    # The template file, the line and 0-based column of the member's name.
    file: str
    line: int
    column: int
    # "Field" (a field id of the SCIP uses) or "Method" (a definition id).
    kind: str
    target: str
    rule: EvidenceRule = GO_TEMPLATE_READ_RULE


def bind(facts, fields, result):
    """The reads of ``facts.template_reads`` whose member one declaration of
    the graph states: ``fields`` (SCIP field definitions: file, line, name,
    id) or a method of ``result``'s definitions. Returns (reads, unbound)."""
    declared = {}
    for field in fields:
        declared.setdefault((field.file, field.line, field.name), []).append(
            ("Field", field.id)
        )
    for d in result.definitions:
        if d.kind == "Method":
            key = (d.file, d.line, d.symbol.rsplit(".", 1)[-1])
            declared.setdefault(key, []).append(("Method", d.id))
    reads, unbound, seen = [], 0, set()
    for file, line, column, _, member, (where, at) in facts.template_reads:
        found = declared.get((where, at, member), ())
        if len(found) != 1:
            unbound += 1
            continue
        read = TemplateRead(file, line, column, *found[0])
        if read not in seen:
            seen.add(read)
            reads.append(read)
    return sorted(reads, key=lambda r: (r.file, r.line, r.column, r.target)), unbound


@dataclass(frozen=True)
class TemplateExecution:
    # The function or method (definition id) whose call at line and 0-based
    # column runs the template file.
    caller: str
    line: int
    column: int
    file: str
    rule: EvidenceRule = GO_TEMPLATE_EXECUTE_RULE


def executions(facts, result):
    """The calls of ``facts.template_executions`` that a function or method
    of ``result``'s definitions holds (the innermost). Returns (executions,
    unbound)."""
    by_file = {}
    for d in result.definitions:
        if d.kind in ("Function", "Method"):
            by_file.setdefault(d.file, []).append(d)
    found, unbound = set(), 0
    for file, line, column, template in facts.template_executions:
        around = [
            d for d in by_file.get(file, ()) if d.line <= line <= (d.end_line or d.line)
        ]
        if not around:
            unbound += 1
            continue
        inner = max(around, key=lambda d: (d.line, d.column))
        found.add(TemplateExecution(inner.id, line, column, template))
    return sorted(found, key=lambda e: (e.caller, e.line, e.column, e.file)), unbound


def read(root, result, fields, packages_directory=None):
    """The template files the Go code of ``result`` runs and the members
    they read, bound to ``fields`` and ``result``'s definitions (the
    tree-sitter tool's ``TEMPLATE_READS``): (reads, runs, unbound)."""
    facts = types_implements.checked_facts(root, result)
    if facts is None:
        return [], [], 0
    reads, unbound_reads = bind(facts, fields, result)
    runs, unbound_runs = executions(facts, result)
    return reads, runs, unbound_reads + unbound_runs
