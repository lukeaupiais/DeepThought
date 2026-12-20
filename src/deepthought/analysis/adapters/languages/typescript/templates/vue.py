"""The fields and methods the templates of Vue single-file components read.

Vue's language tools check a component's template as TypeScript:
@vue/language-core writes the component as the code vue-tsc checks, its
script and every expression of its template in the scope the template gives
it (props, the bindings of ``<script setup>`` or of the Options API,
``v-for`` and slot variables, refs unwrapped), with a source map back to the
component. ``native/vuetemplates/main.js`` hands that code to the TypeScript
compiler through @volar/typescript, as vue-tsc does, and resolves each name
the map leads back into the ``<template>`` block: a property or method that
an interface, type literal or class of the project declares outside the
component is a read of it. The project's own compiler is used when it
installs one, and its packages are read from the copy the run installs
them into, so library types (``ref``, ``defineProps``, a store) resolve.

Here each read binds to the declaration of the graph: a field the SCIP index
defines at that line, or a method the parser declares there. The component's
File node reads it. Nothing is executed and the project's files are not
changed.
"""

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path

from deepthought.common.npm import locate_package
from deepthought.core.tools.evidence import EvidenceRule, register_rule

from .. import dependencies

VUE_TSC_VERSION = "3.4.3"
ENVIRONMENT_VARIABLE = "DEEPTHOUGHT_VUE_TSC"
_HELPER = Path(__file__).parent.parent / "native" / "vuetemplates" / "main.js"

VUE_TEMPLATE_READ_RULE = register_rule(
    EvidenceRule(
        "vue.template-read",
        "resolved",
        "The Vue component's template reads this field or method at this "
        "line: @vue/language-core writes the template's expressions as the "
        "TypeScript vue-tsc checks, in the scope the template gives them "
        "(props, script bindings, v-for and slot variables, refs unwrapped), "
        "and the TypeScript type checker resolves the name, mapped back into "
        "the template, to the property or method declared at the field's or "
        "method's line.",
    )
)


class VueTscUnavailable(RuntimeError):
    pass


@dataclass(frozen=True)
class TemplateRead:
    # The component file, the line and 0-based column of the member's name.
    file: str
    line: int
    column: int
    # "Field" (a field id of the SCIP uses) or "Method" (a definition id).
    kind: str
    target: str
    rule: EvidenceRule = VUE_TEMPLATE_READ_RULE


def locate(environ=None):
    """(node, the vue-tsc package directory): ``$DEEPTHOUGHT_VUE_TSC`` if
    set, else the pinned version beside node or in the engine's cache."""
    return locate_package(
        "vue-tsc",
        VUE_TSC_VERSION,
        ENVIRONMENT_VARIABLE,
        ".vue template",
        VueTscUnavailable,
        environ,
    )


def run(directory, environ=None, timeout=900):
    """The helper's answer for ``directory``: {"reads", "configs",
    "errors", ...}."""
    node, package = locate(environ)
    completed = subprocess.run(
        [node, str(_HELPER), str(package), str(directory)],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=True,
        env=environ,
    )
    return json.loads(completed.stdout)


def bind(found, fields, result, components):
    """The reads of the helper's ``found`` reads, in ``components``, whose
    member one declaration of the graph states: ``fields`` (SCIP field
    definitions: file, line, name, id) or a method of ``result``'s
    definitions. Returns (reads, unbound)."""
    declared = {}
    for field in fields:
        declared.setdefault((field.file, field.line, field.name), []).append(
            ("Field", field.id)
        )
    methods = {}
    for d in result.definitions:
        if d.kind == "Method":
            methods.setdefault((d.file, d.symbol.rsplit(".", 1)[-1]), []).append(d)
    reads, unbound = set(), 0
    for item in found:
        if item["file"] not in components:
            continue
        where, at, name = item["where"], item["at"], item["name"]
        if item["kind"] == "property":
            matches = declared.get((where, at, name), [])
        else:
            matches = [
                ("Method", d.id)
                for d in methods.get((where, name), ())
                if d.line <= at <= (d.end_line or d.line)
            ]
        if len(matches) != 1:
            unbound += 1
            continue
        reads.add(TemplateRead(item["file"], item["line"], item["column"], *matches[0]))
    return sorted(reads, key=lambda r: (r.file, r.line, r.column, r.target)), unbound


def read(root, result, fields, packages_directory=None):
    """The members the Vue components of ``result`` read in their
    templates, bound to ``fields`` and ``result``'s definitions (the
    tree-sitter tool's ``TEMPLATE_READS``): (reads, runs, unbound). A
    component's File node is the reader, so no runs are reported."""
    components = {c.file for c in result.coverage if c.file.endswith(".vue")}
    if not components:
        return [], [], 0
    directory = root
    if packages_directory is not None:
        directory = dependencies.prepare_once(root, packages_directory)["root"]
    try:
        found = run(directory)
    except (
        VueTscUnavailable,
        OSError,
        subprocess.SubprocessError,
        ValueError,
    ):
        return [], [], len(components)
    reads, unbound = bind(found.get("reads", ()), fields, result, components)
    return reads, [], unbound
