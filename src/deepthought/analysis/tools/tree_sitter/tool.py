"""TreeSitterTool backed by the existing standalone declaration extractor.

This bounded port supports Python, TypeScript/TSX and (opt-in) JavaScript/JSX,
Go and Java declarations, static file imports, name-matched calls, and
declared bases.
It does not port the legacy confidence-scored CALLS output, CFG/data-flow
output or claim additional languages.
"""

from collections import defaultdict
import dataclasses
from hashlib import sha256
import importlib.util
import posixpath
from pathlib import Path
import re
import subprocess
import time
from copy import deepcopy

from deepthought._version import __version__
from deepthought.common.background import Background
from . import calls as call_rules
from . import imports as import_rules
from deepthought.analysis.adapters.languages.go import interfaces as go_interfaces
from deepthought.analysis.engine import grammar_gaps
from . import inheritance as base_rules
from deepthought.analysis.engine.orchestrator import (
    RUST_ITEM_MACROS,
    analyze_repository,
    announce_analysis,
    map_in_workers,
)
from deepthought.analysis.engine.generated_files import generated_files
from deepthought.analysis.adapters.languages.typescript import (
    callgraph as js_callgraph,
    modules as ts_modules,
)
from ..scip import calls as scip_calls
from deepthought.analysis.adapters.languages.python import (
    value_calls as python_value_calls,
)
from deepthought.analysis.adapters.languages.python.toolchain.pyright_calls import (
    PyrightDefinitions,
)
from ..scip.signature_types import signature_types
from ..scip.calls import ScipReferences, bind_calls
from ..scip import bases as scip_bases
from ..scip import implements as scip_implements
from deepthought.analysis.adapters.languages.go.toolchain import (
    types_implements as go_types_implements,
)
from deepthought.analysis.engine.edge_coverage import edge_coverage
from deepthought.analysis.adapters.frameworks.fastapi.dependencies import (
    dependency_uses,
)
from deepthought.analysis.adapters.frameworks.pytest.fixtures import FixtureUse
from deepthought.analysis.adapters.languages.python.ast_facts import ast_facts
from deepthought.analysis.adapters.languages.python.runtime import (
    interpreter_for,
    read_ast_facts,
)
from deepthought.analysis.adapters.frameworks.pytest.fixtures import (
    _is_test_module as is_test_module,
)
from ..scip import uses as scip_uses
from deepthought.analysis.tools.service_contracts.contributions import wire_names
from deepthought.analysis.tools.service_contracts.environment import environment_reads
from deepthought.analysis.tools.service_contracts.payloads.wire_fields import (
    members_for,
)
from ..components.tool import environment_name
from ..scip import imports as scip_imports
from deepthought.analysis.adapters.languages.go import callgraph as go_callgraph
from . import file_names
from .contributions import template_reads as template_readers, unnamed_field_writes
from deepthought.analysis.engine.reuse.file_facts import (
    keep_fact,
    keep_file_facts,
    kept_fact,
)
from .syntax import (
    declaration_owners,
    DEFAULT_LANGUAGES,
    LANGUAGES,
    RustExpander,
    declaration_sources,
    make_parser,
    parse_source,
    script_source,
)
from deepthought.core.tools.base import AnalysisTool, ToolCapability, ToolMetadata
from deepthought.core.tools.contracts import (
    NodeData,
    RelationshipData,
    StandardizedOutput,
    ToolExecutionMetadata,
)
from deepthought.core.tools.evidence import EvidenceRule, register_rule
from deepthought.core.tools.registry import register_tool

CONTAINS_RULE = register_rule(
    EvidenceRule(
        "tree-sitter.repository-contains-file",
        "resolved",
        "The file was selected and analyzed under the repository root.",
    )
)
DEFINES_RULE = register_rule(
    EvidenceRule(
        "tree-sitter.file-defines-declaration",
        "resolved",
        "The parse tree of the file contains this named declaration.",
    )
)
LITERAL_VALUE_RULE = register_rule(
    EvidenceRule(
        "tree-sitter.function-literal-value",
        "resolved",
        "The parse tree places a function literal named by where it is written "
        "(passed to a call after a string, or returned) within this "
        "declaration, or at the top of this file, which hands it on as a value: "
        "whatever runs it runs because this code passed or returned it.",
    )
)
NESTS_RULE = register_rule(
    EvidenceRule(
        "tree-sitter.declaration-contains-declaration",
        "resolved",
        "The parse tree places the inner declaration within the outer one; the "
        "outer is the innermost declaration whose span encloses it.",
    )
)

GO_RECEIVER_RULE = register_rule(
    EvidenceRule(
        "tree-sitter.go-method-receiver",
        "resolved",
        "A Go method's receiver names this type, declared in the same "
        "package (same directory and package clause), where the language "
        "requires a method's receiver type to be. Types declared once per "
        "build (files with build constraints) each contain it.",
    )
)

# Go declarations a method's receiver can name.
_GO_TYPE_KINDS = frozenset({"Struct", "Interface", "Type", "Class"})
_GO_PACKAGE = re.compile(rb"^\s*package\s+(\w+)", re.MULTILINE)


def _go_receiver_links(root, definitions, owned, repo_url):
    """CONTAINS from each Go type to the methods its receiver names, for
    methods no declaration encloses."""
    packages = {}

    def package(file):
        if file not in packages:
            try:
                text = (Path(root) / file).read_bytes()
            except OSError:
                text = b""
            # Comments before the clause (build constraints, licences).
            text = re.sub(rb"//[^\n]*|/\*.*?\*/", b"", text, flags=re.DOTALL)
            found = _GO_PACKAGE.search(text)
            packages[file] = found.group(1) if found else None
        return packages[file]

    def key(d, name):
        return (posixpath.dirname(d.file), package(d.file), name)

    go = [d for d in definitions if d.file.endswith(".go")]
    types = {}
    for d in go:
        if d.kind in _GO_TYPE_KINDS and "." not in d.symbol:
            types.setdefault(key(d, d.symbol), []).append(d)
    links = []
    for d in go:
        if d.kind != "Method" or d.id in owned or "." not in d.symbol:
            continue
        receiver = d.symbol.split(".", 1)[0]
        for owner in types.get(key(d, receiver), ()):
            links.append(
                RelationshipData(
                    "CONTAINS",
                    [owner.kind, "Symbol"],
                    {
                        "qualified_name": f"{repo_url}::{owner.file}::{owner.symbol}::{owner.id}",
                        "repo_url": repo_url,
                    },
                    [d.kind, "Symbol"],
                    {
                        "qualified_name": f"{repo_url}::{d.file}::{d.symbol}::{d.id}",
                        "repo_url": repo_url,
                    },
                    {"line": d.line, **_evidence(GO_RECEIVER_RULE)},
                )
            )
    return links


PACKAGE_USE_RULE = register_rule(
    EvidenceRule(
        scip_uses.PACKAGE_USE_RULE,
        "resolved",
        "A SCIP index covering the file records a reference, outside an "
        "import, to a symbol no index of the workspace defines, whose "
        "package (the symbol's manager, name and version) is not a standard "
        "library: the innermost parsed declaration around it (or its file) "
        "uses that ExternalPackage. Calls, types, fields and values alike; "
        "one edge per declaration and package, with the first site, the "
        "number of sites and the symbols' short names.",
    )
)
USE_RULES = {
    kind: register_rule(EvidenceRule(scip_uses.RULES[kind], "resolved", text))
    for kind, text in {
        scip_uses.USES_TYPE: "A SCIP index covering the file records a "
        "reference, not at a call's name or in an import, to a symbol whose "
        "definition is the name of this parsed class, struct, interface, type "
        "alias or enum; the source is the innermost parsed declaration around "
        "the reference, or its file. The first site and the number of sites "
        "are kept.",
        scip_uses.REFERENCES_FUNCTION: "As scip.use-type, for a parsed "
        "function or method the reference names without calling it there: "
        "passed as a value, registered as a handler, stored in a table.",
        scip_uses.READS_FIELD: "As scip.use-type, for a field the index "
        "defines on a parsed type (a term T#name.), where the syntax around "
        "the reference does not assign to it.",
        scip_uses.WRITES_FIELD: "As scip.use-field-read, where the reference "
        "is the target of an assignment, augmented assignment, ++ or --, "
        "del, or the key of a Go composite literal element (T{Field: v}).",
        scip_uses.READS_VALUE: "As scip.use-field-read, for a module-level "
        "value (scip.value-definition: a TypeScript or JavaScript const, let "
        "or var that is not a function, a Python module assignment, a Go "
        "package var or const), where the syntax around the reference does "
        "not assign to it.",
        scip_uses.WRITES_VALUE: "As scip.use-value-read, where the reference "
        "is the target of an assignment, augmented assignment, ++ or --.",
        scip_uses.COPIES_FIELD: "From a field to a field: a scip.use-field-write "
        "of the target whose assigned value (an assignment's right side, by "
        "position when both sides are lists, or a Go composite literal "
        "element's value) is a scip.use-field-read of the source, as a member "
        "access, possibly in parentheses, awaited or asserted: the target "
        "holds the source's value (dto.Name = row.Name, T{Name: row.Name}).",
        scip_uses.DISPATCHES_TO: "From a member to a function: a "
        "scip.use-function-value of the target is the whole value of a keyed "
        "entry (a JSX attribute onSubmit={save}, an object literal property "
        "{onSubmit: save} or {save}, a Go keyed composite literal element "
        "T{OnSubmit: save}, a Python keyword argument on_click=save), and "
        "the index resolves the key to the source: a method or field the "
        "index defines on a type. A call of the member can run the function, "
        "as a call of an interface method runs an implementation.",
    }.items()
}
ENV_TAG_RULE = register_rule(
    EvidenceRule(
        "tree-sitter.env-go-struct-tag",
        "pattern_matched",
        'The Go struct field (a SCIP-defined Field) has an env:"NAME" tag, '
        "the tag Netflix/go-env and caarlos0/env decode the variable NAME "
        "into; whether the struct is decoded is not checked.",
    )
)
FIELD_RULE = register_rule(
    EvidenceRule(
        scip_uses.FIELD_RULE,
        "resolved",
        "A SCIP index covering the file defines a term on a type (T#name.) at a "
        "position inside this parsed class, struct, interface or enum, the "
        "innermost such declaration around it.",
    )
)
VALUE_RULE = register_rule(
    EvidenceRule(
        scip_uses.VALUE_RULE,
        "resolved",
        "A SCIP index covering the file defines a term directly in a package, "
        "module or file namespace (path/name.), outside any type or function, "
        "where no parsed declaration is named and no import statement stands.",
    )
)
PACKAGE_RULES = {
    rule.rule_id: rule
    for rule in (
        register_rule(
            EvidenceRule(
                scip_imports.SCIP_PYTHON_IMPORT_PACKAGE,
                "resolved",
                "scip-python (pyright) resolves the module an absolute import "
                "names to an installed distribution or the standard library, "
                "which the index names with its version; the package's own "
                "files are not analyzed.",
            )
        ),
        register_rule(
            EvidenceRule(
                scip_imports.SCIP_GO_IMPORT_PACKAGE,
                "resolved",
                "scip-go (the go command's package loading) resolves the import "
                "path to a package of another module, or of the standard "
                "library, which the index names with the module's version; its "
                "files are not analyzed.",
            )
        ),
        register_rule(
            EvidenceRule(
                scip_imports.SCIP_SCRIPT_IMPORT_PACKAGE,
                "resolved",
                "scip-typescript (the TypeScript compiler's module resolution) "
                "resolves the specifier to a file of an npm package, which the "
                "index names with the version its package.json declares; the "
                "package's files are not analyzed.",
            )
        ),
    )
}
FIXTURE_PARAMETER_RULE = register_rule(
    EvidenceRule(
        "pytest.fixture-parameter",
        "pattern_matched",
        "A test or fixture parameter names a pytest fixture, found as pytest "
        "looks it up: the class, the module, then conftest.py in each "
        "directory up to the root "
        "(deepthought.analysis.adapters.frameworks.pytest.fixtures).",
    )
)
FIXTURE_MARK_RULE = register_rule(
    EvidenceRule(
        "pytest.fixture-usefixtures",
        "pattern_matched",
        "@pytest.mark.usefixtures on a test or test class names a pytest "
        "fixture, found as pytest looks it up.",
    )
)
FIXTURE_AUTOUSE_RULE = register_rule(
    EvidenceRule(
        "pytest.fixture-autouse",
        "pattern_matched",
        "A pytest fixture declared autouse=True in the test's class, module or "
        "a conftest.py above it, which pytest runs for every test that sees it.",
    )
)
# Library names stored on one USES_PACKAGE link: a plan that names the
# parts of a package it changes reads them, and a cut list cannot clear a use.
_SYMBOLS = 200

_FIXTURE_RULES = {
    "parameter": FIXTURE_PARAMETER_RULE,
    "usefixtures": FIXTURE_MARK_RULE,
    "autouse": FIXTURE_AUTOUSE_RULE,
}
DEPENDENCY_RULE = register_rule(
    EvidenceRule(
        "fastapi.depends",
        "resolved",
        "The SCIP index resolves a call to FastAPI's own Depends or Security, "
        "and the dependency written in it to one parsed declaration "
        "(deepthought.analysis.adapters.frameworks.fastapi.dependencies); "
        "FastAPI calls it for the "
        "endpoint, router or dependency the call belongs to.",
    )
)

UNLINKED_CALL_RULE = register_rule(
    EvidenceRule(
        "tree-sitter.call-site-unlinked",
        "resolved",
        "The parse tree places this call inside the declaration (or at the top "
        "level of the file); no call rule links it to exactly one declaration, "
        "for the reason the call site records.",
    )
)

SIGNATURE_TYPE_RULE = register_rule(
    EvidenceRule(
        "scip.signature-type-reference",
        "resolved",
        "A SCIP index records a reference inside the declaration's signature "
        "(the parse tree's span of the declaration up to its body: receiver, "
        "type parameters, parameters with their annotations and defaults, "
        "result type) to a symbol it defines at a type declaration of the "
        "repository (class, interface, struct, type alias, enum).",
    )
)

IMPORT_RULES = {
    rule.rule_id: rule
    for rule in (
        register_rule(
            EvidenceRule(
                import_rules.PYTHON_RELATIVE_MODULE,
                "resolved",
                "A relative import names a package or module file analyzed at "
                "that path; a package directory takes precedence over a module.",
            )
        ),
        register_rule(
            EvidenceRule(
                import_rules.PYTHON_ABSOLUTE_MODULE,
                "name_matched",
                "The dotted module name equals the path of an analyzed file under "
                "the repository root or src/; the runtime import path is not checked.",
            )
        ),
        register_rule(
            EvidenceRule(
                import_rules.PYTHON_FROM_IMPORT_SUBMODULE,
                "name_matched",
                "A name imported from a package equals an analyzed submodule; the "
                "package itself may define that name instead.",
            )
        ),
        register_rule(
            EvidenceRule(
                scip_imports.SCIP_PYTHON_IMPORT_MODULE,
                "resolved",
                "scip-python (pyright) resolves the module an absolute import "
                "names from the interpreter's search path (the project's source "
                "roots, installed dependencies, the standard library) to a "
                "document of the index, which is the analyzed file.",
            )
        ),
        register_rule(
            EvidenceRule(
                scip_imports.SCIP_GO_IMPORT_MODULE,
                "resolved",
                "scip-go (the go command's package loading, through go.mod and "
                "replace directives) resolves the import path to a package whose "
                "files the index defines; the link reaches each of its non-test "
                "files.",
            )
        ),
        register_rule(
            EvidenceRule(
                scip_imports.SCIP_SCRIPT_IMPORT_MODULE,
                "resolved",
                "scip-typescript (the TypeScript compiler's module resolution, "
                "through tsconfig, package.json and workspaces) resolves the "
                "specifier to a document of the index, which is the analyzed "
                "file.",
            )
        ),
        register_rule(
            EvidenceRule(
                import_rules.GO_MODULE_PACKAGE,
                "resolved",
                "A Go import path inside the importing file's own module (the "
                "nearest go.mod) names the directory at that path below the "
                "module root; the link reaches every non-test file of its "
                "package. vendor/, replace directives and go.work are not read.",
            )
        ),
        register_rule(
            EvidenceRule(
                import_rules.GO_REPOSITORY_MODULE_PACKAGE,
                "resolved",
                "A Go import path inside another module of the repository "
                "(the go.mod with the longest module path prefixing it) names "
                "the directory at that path below that module's root: the copy "
                "the repository holds, which a replace directive or go.work "
                "points the import at. The link reaches every non-test file of "
                "its package.",
            )
        ),
        register_rule(
            EvidenceRule(
                import_rules.JAVA_PACKAGE_MEMBER,
                "resolved",
                "A Java import names a package or type that analyzed files "
                "declare under exactly one source root (the directory above "
                "the package path); a type links to its declaring file, a "
                "package wildcard to every file of the package.",
            )
        ),
        register_rule(
            EvidenceRule(
                import_rules.RUST_MODULE_FILE,
                "resolved",
                "A Rust 'mod name;' includes the file Cargo's module layout "
                "gives: name.rs or name/mod.rs beside a crate root (a file a "
                "Cargo.toml target names, lib.rs, "
                "main.rs, build.rs, or an undeclared file in src/bin or in "
                "tests, benches or examples outside src) or mod.rs, and in "
                "the directory named after any other declaring file; a "
                "#[path] attribute names the file from the declaring file's "
                "directory. Exactly one such file exists.",
            )
        ),
        register_rule(
            EvidenceRule(
                import_rules.RUST_CRATE_ROOT,
                "resolved",
                "A Cargo.toml package's library ([lib] path, default "
                "src/lib.rs) or a [[bin]], [[test]], [[example]] or [[bench]] "
                "path names its crate root file, read from the manifest's "
                "directory, and that file exists.",
            )
        ),
        register_rule(
            EvidenceRule(
                import_rules.RUST_USE_DECLARED,
                "resolved",
                "A Rust use path, read from the declaring module (crate, self, "
                "super, a local module or type, or a workspace library by "
                "crate name), goes through the crate's module tree of mod "
                "declarations to a module whose file declares the next name, "
                "or names that module itself.",
            )
        ),
        register_rule(
            EvidenceRule(
                import_rules.RUST_USE_MODULE,
                "resolved",
                "A Rust use path goes through the crate's module tree to a "
                "module whose file neither declares the next name nor "
                "re-exports a declaration of it (a constant, static or "
                "generated item); the link is to that module's file.",
            )
        ),
        register_rule(
            EvidenceRule(
                import_rules.RUST_USE_REEXPORT,
                "resolved",
                "A Rust use path reaches a module that does not declare the "
                "next name but binds it with its own use (or, when none does, "
                "its glob uses supply it); following those uses reaches the "
                "file that declares it. Each #[cfg] meaning is linked.",
            )
        ),
        register_rule(
            EvidenceRule(
                import_rules.RUST_USE_EXPORTED_MACRO,
                "resolved",
                "A Rust use path names a macro at a crate's root, and a "
                "#[macro_export] macro_rules! of that name is defined in a file "
                "of that crate, which places it there.",
            )
        ),
        register_rule(
            EvidenceRule(
                import_rules.PHP_USE_DECLARED,
                "resolved",
                "A PHP 'use' or 'use function' names, ignoring ASCII case, a "
                "class, interface, trait, enum or function that exactly one "
                "analyzed file declares outside any function body. Composer "
                "autoload configuration is not read.",
            )
        ),
        register_rule(
            EvidenceRule(
                import_rules.C_INCLUDE_RELATIVE,
                "resolved",
                "A C '#include \"path\"' names the analyzed file at that path "
                "relative to the directory of the including file, which the "
                "compiler searches first. Include paths given to the compiler "
                "are not read.",
            )
        ),
        register_rule(
            EvidenceRule(
                import_rules.PHP_USE_NAMESPACE,
                "resolved",
                "A PHP 'use' names no declared class-like type but a namespace "
                "that analyzed files declare types or functions in; the link "
                "reaches every such file.",
            )
        ),
        register_rule(
            EvidenceRule(
                import_rules.RUST_EXTERN_CRATE,
                "resolved",
                "A Rust 'extern crate name;' names the one workspace library "
                "with that crate name.",
            )
        ),
        register_rule(
            EvidenceRule(
                import_rules.JAVA_SAME_SOURCE_ROOT,
                "name_matched",
                "Several source roots declare the imported package or type; "
                "the importing file's own source root is chosen. Which root "
                "a build puts on the class path is not read.",
            )
        ),
    )
}
NEST_INJECTED_CALL_RULE = register_rule(
    EvidenceRule(
        ts_modules.NEST_INJECTED_CALL,
        "resolved",
        "A TypeScript call this.p.m() in a class whose constructor parameter "
        "property p NestJS injects links to m of the class a class provider "
        "({provide: token, useClass: C}) binds p's token to: the argument of "
        "p's @Inject(token) (Inject from @nestjs/common), or else the class "
        "p's type names. The TypeScript compiler's checker resolves the "
        "token and the class; m is the method C declares or inherits through "
        "extends.",
    )
)
PYTHON_CALL_PARAMETER_VALUE_RULE = register_rule(
    EvidenceRule(
        python_value_calls.PYTHON_CALL_PARAMETER_VALUE,
        "resolved",
        "A Python call written as a parameter's name that no other rule "
        "links (def apply(f, x): return f(x)) links to each function, method "
        "or class passed to that parameter: a call the index or pyright "
        "links binds its arguments as Python does, an argument's name is "
        "resolved by the SCIP index, and values a caller passes on through "
        "its own parameters are followed. A parameter the body rebinds takes "
        "part in nothing. No maintained points-to tool runs on current "
        "Python, so the binding is this rule's.",
    )
)
JS_CALL_POINTS_TO_RULE = register_rule(
    EvidenceRule(
        js_callgraph.JS_CALL_POINTS_TO,
        "resolved",
        "A JavaScript or TypeScript call that no other rule links (through a "
        "callback, a function taken from an array, map or object, a hook "
        "registered and run later) links to each parsed function the pinned "
        "Jelly call graph (a points-to analysis of the repository's own "
        "files, installed packages left out) says may be called there.",
    )
)
IMPORT_RULES[ts_modules.TYPESCRIPT_COMPILER_MODULE] = register_rule(
    EvidenceRule(
        ts_modules.TYPESCRIPT_COMPILER_MODULE,
        "resolved",
        "A JavaScript or TypeScript import links to the file the TypeScript "
        "compiler resolves its specifier to, under the options of the "
        "project that includes the importing file.",
    )
)


def _declaration_sources(root, result, read=None):
    """Declaration source text from the analyzed bytes, and files that changed.

    ``read`` holds the sources the analysis found while parsing ({file:
    sources}, analyze_repository's ``sources``): from the bytes it recorded.
    Each other analyzed file is read again; it contributes only if its
    digest equals the one the analysis recorded, so stored text always
    matches the facts. Those files are read in the analysis's file reader
    workers.
    """
    read = {} if read is None else read
    item_macros = tuple(
        name
        for name in dict(result.analyzer_versions).get(RUST_ITEM_MACROS, "").split(",")
        if name
    )
    jobs = [
        (str(root), item.file, item.language, item.digest, result.repository_id)
        + (item_macros,)
        for item in result.coverage
        if item.status in {"analyzed", "partial"}
        and item.digest is not None
        and Path(item.file).suffix in LANGUAGES.get(item.language, ((),))[0]
    ]
    # A file's sources depend only on its bytes (its digest), its
    # language, the repository id and the item macros, so they are kept
    # between runs (``file_facts``): only files read for the first time
    # with these inputs are parsed again.
    found_again = {}
    again = []
    for job in jobs:
        if job[1] in read:
            continue
        kept = kept_fact(_SOURCES_FACT, job[1:])
        if kept is None:
            again.append(job)
        elif _digest_of(root, job[1]) != job[3]:
            # Changed since the analysis: its text would not match.
            found_again[job[1]] = None
        else:
            found_again[job[1]] = kept
    for job, found in zip(again, map_in_workers(_file_declaration_sources, again)):
        found_again[job[1]] = found
        if found is not None:
            keep_fact(_SOURCES_FACT, job[1:], found)
    sources, changed = {}, []
    for job in jobs:
        found = read[job[1]] if job[1] in read else found_again[job[1]]
        if found is None:
            changed.append(job[1])
        else:
            sources.update(found)
    return sources, sorted(changed)


_AST_FILE_FACT = "tree_sitter.python_ast_file"
_AST_FIXTURES_FACT = "tree_sitter.python_ast_fixtures"


def _kept_ast_facts(root, sources):
    """``read_ast_facts`` of ``sources``, with what an earlier run read
    kept (``file_facts``): a file's own facts (whether it parses, its
    dependency and parameter facts) by its text and the interpreter, and
    the fixture uses by the text of every test module, the only files they
    read. Only files whose text changed are read again, with every test
    module when one of them changed."""
    interpreter = interpreter_for(root)
    reading = (interpreter.executable, interpreter.version)

    def digest(text):
        return sha256(text.encode("utf-8", "surrogatepass")).hexdigest()

    digests = {path: digest(text) for path, text in sources.items()}
    tests = tuple(sorted((p, d) for p, d in digests.items() if is_test_module(p)))
    fixtures = kept_fact(_AST_FIXTURES_FACT, (reading, tests))
    own = {p: kept_fact(_AST_FILE_FACT, (reading, p, d)) for p, d in digests.items()}
    wanted = {
        p for p in sources if own[p] is None or (fixtures is None and is_test_module(p))
    }
    if fixtures is None and not tests:
        fixtures = (interpreter.version, [])
    read, reader = (None, interpreter)
    if wanted:
        read, reader = read_ast_facts(
            root, {p: sources[p] for p in sorted(wanted)}, interpreter=interpreter
        )
        if reader is interpreter:
            # Kept only when the interpreter asked for read them.
            for p in wanted:
                own[p] = (
                    read["unparsed"].get(p),
                    read["dependencies"].get(p),
                    read["parameters"].get(p),
                )
                keep_fact(_AST_FILE_FACT, (reading, p, digests[p]), own[p])
            if fixtures is None:
                fixtures = (read["python"], read["fixtures"])
                keep_fact(_AST_FIXTURES_FACT, (reading, tests), fixtures)
        else:
            # The interpreter failed: everything as the fallback read it.
            return read_ast_facts(root, sources, interpreter=interpreter)
    python = fixtures[0] if fixtures is not None else read["python"]
    return {
        "python": python,
        "unparsed": {p: f[0] for p, f in sorted(own.items()) if f[0] is not None},
        "fixtures": fixtures[1],
        "dependencies": {p: f[1] for p, f in sorted(own.items()) if f[0] is None},
        "parameters": {p: f[2] for p, f in sorted(own.items()) if f[0] is None},
    }, reader


_DECLARATION_PARSERS = {}


def _digest_of(root, file):
    """The digest of a workspace file's bytes now, or None."""
    try:
        return sha256((Path(root) / file).read_bytes()).hexdigest()
    except OSError:
        return None


_SOURCES_FACT = "tree_sitter.declaration_sources"


def _file_declaration_sources(job):
    """One file's declaration sources, or None when its bytes no longer
    have the analyzed digest."""
    root, file, language, digest, repository_id, item_macros = job
    try:
        content = (Path(root) / file).read_bytes()
    except OSError:
        return None
    if sha256(content).hexdigest() != digest:
        return None
    # A Vue component is read as its script blocks.
    suffix, content = script_source(file, content)
    key = (language, suffix)
    if key not in _DECLARATION_PARSERS:
        _DECLARATION_PARSERS[key] = make_parser(language, suffix)
    return declaration_sources(
        parse_source(_DECLARATION_PARSERS[key], language, suffix, content),
        content,
        repository_id,
        file,
        expander=RustExpander(content, list(item_macros))
        if language == "rust"
        else None,
        language=language,
    )


_CALL_RULE_TEXT = {
    call_rules.CALL_LEXICAL_NAME: "A bare callee name equals a function or class "
    "declared in an enclosing lexical scope of the same file; in JavaScript "
    "and TypeScript, the declaration that the call's block and function "
    "scopes give.",
    call_rules.CALL_IMPORTED_NAME: "A bare callee name is bound by an import "
    "whose module file declares that name at top level.",
    call_rules.CALL_MODULE_ATTRIBUTE: "A callee 'module.name' uses a module "
    "import binding whose file declares that name at top level; a Go import "
    "without an alias binds the imported package's declared name.",
    call_rules.CALL_PYTHON_REEXPORT: "A Python callee bound by an import, bare "
    "or as 'module.name', names a module that does not declare the name but "
    "binds it with exactly one 'from M import name'; that import is followed, "
    "step by step, to the module that declares it at top level.",
    call_rules.CALL_JS_STATIC_METHOD: "A JavaScript or TypeScript callee "
    "'C.m' whose C is the class declared where the call's scopes see C, or "
    "the one class a named import binds to C (followed as for an imported "
    "name), and m a method that class declares 'static'. Static methods it "
    "inherits are not followed.",
    call_rules.CALL_JS_TYPED_RECEIVER: "A JavaScript or TypeScript 'x.m()' "
    "where the declaration of x the call sees annotates it with a class or "
    "top-level interface (also 'T | undefined' or 'T | null') or "
    "initializes it with 'new' of a class, the type found as for a static "
    "method's C, links to the method m that class declares or inherits "
    "through 'extends', or that interface or the interfaces it extends "
    "declare. A field of that name in a class on the way, or a base that "
    "names no repository class or interface, stops the lookup.",
    call_rules.CALL_JS_MEMBER_CHAIN: "A JavaScript or TypeScript 'x.a.m()', "
    "'this.a.m()' or 'y.m()' where y is declared from such a chain (or "
    "destructured from it): the class x holds, as for a typed receiver, or "
    "the class around an instance method for 'this', then the class each "
    "field or getter on the way is annotated with or constructs, declared "
    "or inherited through 'extends', links to the instance method m of the "
    "last one.",
    call_rules.CALL_PYTHON_TYPED_RECEIVER: "A Python 'x.m()' where x is a "
    "parameter annotated with a repository class, or a local whose one "
    "binding calls or annotates that class, links to m declared on the "
    "class or inherited through its declared bases.",
    call_rules.PYTHON_CALL_SUPER: "A Python 'super().m()' written directly in a "
    "method of class C links to the m that C's declared bases declare or "
    "inherit, in the method resolution order after C (depth first, left to "
    "right, with no class reached twice); a base that names no repository "
    "class stops the lookup.",
    call_rules.PYTHON_CALL_SELF_INHERITED: "A Python 'self.m()' in a class that "
    "declares no m links to the m its declared bases declare or inherit, in "
    "the method resolution order (depth first, left to right, with no class "
    "reached twice); a base that names no repository class stops the lookup. "
    "A subclass's override is not followed.",
    call_rules.CALL_SELF_METHOD: "A self.name or this.name callee equals a "
    "method declared in the enclosing class body; inheritance is not followed.",
    call_rules.CALL_PRIVATE_NAME: "A JavaScript or TypeScript 'obj.#m()' "
    "names a private method that the innermost enclosing class declares, "
    "whatever 'obj' is; private names are scoped to the class body.",
    call_rules.CALL_PACKAGE_NAME: "A bare callee name equals a function declared "
    "at top level by another file in the same directory with the same package "
    "clause; build constraints are not evaluated.",
    call_rules.GO_CALL_CONVERSION: "A Go call 'T(x)' whose bare callee names no "
    "function of the package but one named type declared at top level by a file "
    "of the same directory and package clause is a conversion to that type; build "
    "constraints are not evaluated.",
    call_rules.JAVA_ENCLOSING_METHOD: "A bare Java method name is declared by "
    "the innermost enclosing type that declares or inherits a method of that "
    "name; argument types are not checked.",
    call_rules.JAVA_STATIC_IMPORT: "A bare Java method name is a method of a "
    "type the file imports statically, by name or with a wildcard.",
    call_rules.JAVA_TYPE_MEMBER: "In a Java call 'T.name', T denotes a type by "
    "Java's lookup order (enclosing and local types, single-type imports, the "
    "package, wildcard imports, then a qualified name) that declares the "
    "method; a variable that obscures the type is not checked.",
    call_rules.JAVA_TYPED_RECEIVER: "In a Java call 'x.name' or 'this.x.name', "
    "the declaration of the local variable, parameter or field x in scope "
    "writes a class type T (or 'var x = new T()'), T denotes a type by Java's "
    "lookup order, and T declares or inherits the method; argument types are "
    "not checked.",
    call_rules.JAVA_CHAINED_RECEIVER: "In a Java call 'e.name' whose receiver e "
    "is itself a method call, e's call links to a method whose declared return "
    "type T (written where that method is declared) denotes a type by Java's "
    "lookup order; for 'new T(...).name', T as written. T declares or inherits "
    "the method, chosen among overloads as other Java calls are.",
    call_rules.PYTHON_CALL_ATTRIBUTE_RECEIVER: "In a Python call "
    "'x.a.name' (any number of attributes), x is the first parameter of an "
    "instance method directly in a class body, not rebound (the class around "
    "it), or has a class as for 'x.name' with a typed receiver; each "
    "attribute's class is the one the first class declaring that name in the "
    "method resolution order gives it: its annotation in the class body or "
    "on 'self.a: T = ...', or else, when every assignment its instance "
    "methods make is 'self.a = p' from a parameter 'p: T', 'self.a = T(...)' "
    "or None, and the class assigns it nothing else, that one T; the last "
    "class declares or inherits the method through its declared bases.",
    call_rules.PYTHON_CALL_RESULT_RECEIVER: "In a Python call 'x.name' where "
    "the one binding of the local x in its function is 'x = f(...)' (x is no "
    "parameter and the function imports nothing), the call f(...) links to a "
    "function or method whose return annotation names one repository class "
    "(T, m.T, Optional[T], T | None), looked up where that function is "
    "defined; that class declares or inherits the method through its "
    "declared bases.",
    call_rules.JAVA_STATIC_FIELD_RECEIVER: "In a Java call 'T.F.name' where no "
    "variable or field named by the first name of T can be in scope (none "
    "declared around the call, and no type around it may inherit one), T "
    "denotes a type by Java's lookup order that declares the static field or "
    "enum constant F, whose declaration writes a class type U (an enum "
    "constant: its enum); U declares or inherits the method, chosen among "
    "overloads as other Java calls are.",
    call_rules.JAVA_GETCLASS_ARGUMENT: "A Java call among overloads that only "
    "an argument 'e.getClass()' or 'getClass()' tells apart, with the "
    "supertypes of JDK types as for the JDK-supertypes rule: Object declares "
    "getClass() final (JLS 4.3.2), so that argument is a java.lang.Class, "
    "and exactly one overload is the one javac chooses (JLS 15.12.2).",
    call_rules.JAVA_JDK_SUPERTYPES: "A Java call among overloads that only the "
    "supertypes of JDK types tell apart: for a type that a single-type import, "
    "a canonical java. name, or java.lang and the file's on-demand imports "
    "name in one of the JDK packages java_platform.json lists in full, its "
    "supertypes are those the JDK declares (tools/JavaPlatformTypes.java, JDK "
    "21), a repository enum or record extends java.lang.Enum or "
    "java.lang.Record, and a JDK type is no repository subtype; with those, "
    "exactly one overload is the one javac chooses (JLS 15.12.2).",
    call_rules.JAVA_TYPE_NAME: "A Java 'new T(...)' names a type by Java's "
    "lookup order; the link reaches the type's declaration.",
    call_rules.JAVA_INHERITED_METHOD: "A Java method name, bare, after 'this.' "
    "or after a type 'T.', is not declared by the type found but by one of "
    "its declared bases, followed through the repository; a nearer method "
    "with the same parameter count overrides it, and argument types are not "
    "checked.",
    call_rules.JAVA_PLATFORM_ARGUMENT: "Java overloads that the argument types "
    "written leave open are told apart because an argument's type is a "
    "single-type import from a 'java.' package, which only the JDK defines, "
    "and so is no subtype of a repository type; the method is found by the "
    "lookup the call would otherwise use.",
    call_rules.JAVA_FIELD_ARGUMENT: "Java overloads that the argument types "
    "written leave open are told apart by an argument 'X.f' whose X no "
    "variable or field declared around the call in its file names: X is "
    "taken as the type it names, and f as that type's static field or enum "
    "constant with its declared type. A field named X that the enclosing "
    "class inherits would be the one named instead; the method is found by "
    "the lookup the call would otherwise use.",
}
CALL_RULES = {
    rule_id: register_rule(EvidenceRule(rule_id, "name_matched", text))
    for rule_id, text in _CALL_RULE_TEXT.items()
}
# Rust has no overloading: a call path read like a use path names one
# declaration in each configuration. A Go variable's type is the one its
# declaration writes, and a type's own methods come before promoted ones.
CALL_RULES.update(
    {
        rule_id: register_rule(EvidenceRule(rule_id, "resolved", text))
        for rule_id, text in {
            call_rules.CALL_TS_COMPILER_EXPORT: "A JavaScript or TypeScript "
            "callee bound by an import, bare or as 'module.name', names a "
            "module that the TypeScript compiler resolves the import to; the "
            "compiler follows the module's export of that name (export ... "
            "from, export *, export { x }) to the declaration in another "
            "file. A declaration file's import runs the implementation beside "
            "it with the same stem.",
            call_rules.CALL_TS_DECLARATION_FILE: "A JavaScript or TypeScript "
            "callee bound by an import that the TypeScript compiler resolves "
            "to a declaration file (.d.ts) with no analyzed implementation "
            "beside it links to the declaration there that the compiler "
            "says the file exports under that name: what the call is typed "
            "against, not the code it runs.",
            call_rules.CALL_TS_EXPORT_CONFLICT: "A JavaScript or TypeScript "
            "callee bound by an import whose export the language rejects, in "
            "the imported module or one the TypeScript compiler follows it "
            "through: two exports of the name, or two 'export *' that give "
            "it. The compiler reports the error and keeps one declaration, "
            "which the call links to; the program does not link at run time.",
            call_rules.GO_CALL_TYPED_RECEIVER: "A Go call 'x.M()' or "
            "'x.f.M()' where x is declared in the function around the call (a "
            "parameter, receiver, named result, 'var x T', or 'x := T{...}', "
            "'&T{...}', 'new(T)' or 'x := e', the innermost declaration "
            "visible at the call) links to the method M declared on the "
            "receiver's type T, in the package that declares T. The type is "
            "followed from what is written: a variable's declaration, a "
            "struct field's declared type, the first declared result of a "
            "method or of a function 'F()' or 'pkg.F()', the element of a "
            "slice or array (of a named slice type too), a type assertion, a "
            "conversion 'T(e)', the first result of a function literal bound to a "
            "local; a "
            "step that names nothing, or more than one declaration, leaves the "
            "call unresolved. Promoted methods of embedded fields are not "
            "followed.",
            call_rules.RUST_CALL_PATH: "A Rust call's path, read from the "
            "caller's module as a use path is (through modules, uses and globs, "
            "after the uses written in the function bodies around the call), "
            "names a function or tuple struct declared there.",
            call_rules.RUST_CALL_LOCAL_ITEM: "A Rust call's single name is a "
            "function or tuple struct declared in a function body around the "
            "call.",
            call_rules.RUST_CALL_ASSOCIATED: "A Rust call 'Type::f' or "
            "'Self::f' names a type (read as a call's path is, or the type of "
            "the impl around the call) whose impls declare 'f': an inherent "
            "impl's first, else a trait impl's or a provided method of a trait "
            "it implements.",
            call_rules.RUST_CALL_SELF_METHOD: "A Rust 'self.m()' in an impl "
            "names 'm' as 'Self::m' does; in a trait body, the trait's own "
            "method 'm'.",
            call_rules.RUST_CALL_TYPED_RECEIVER: "A Rust 'x.m()' where the "
            "innermost declaration of the local x (a parameter or 'let' that "
            "binds x alone) writes a type 'A', '&A', 'm::A<T>' or 'Self' names "
            "'m' as 'A::m' does, read from the call.",
            call_rules.RUST_CALL_RESULT_RECEIVER: "A Rust 'x.m()' whose "
            "receiver is the result of a call, written in place ('T::new().m()', "
            "'x.a().m()') or bound by an untyped 'let x = T::new();', that "
            "links to a function whose return type writes a type 'A', '&A', "
            "'m::A<T>' or 'Self' names 'm' as 'A::m' does, 'A' read where the "
            "function is declared.",
            call_rules.RUST_CALL_ENUM_VARIANT: "A Rust 'E::V(...)' or "
            "'Self::V(...)' where 'E' (read as a call's path is) or the type of "
            "the impl around the call is an enum that declares the variant "
            "'V' names that variant, ahead of any associated function.",
            call_rules.C_CALL_STATIC: "A C call 'f(...)' in a file whose "
            "translation unit (the file and the files its quoted includes "
            "reach) declares a function 'f' 'static' names the unit's "
            "definition of 'f', unless a parameter, local or file-scope variable, or a macro "
            "anywhere in the repository's C files, is named 'f'.",
            call_rules.C_CALL_EXTERNAL: "A C call 'f(...)' in a file whose "
            "translation unit declares no function 'f' 'static' names the one definition of 'f' "
            "without 'static' in the repository's C files, unless a parameter, "
            "local or file-scope variable, or a macro anywhere in those files, "
            "is named 'f'.",
        }.items()
    }
)

_BASE_RULE_TEXT = {
    base_rules.BASE_LEXICAL_NAME: "A base named in a class or interface "
    "declaration equals a class or interface declared in an enclosing lexical "
    "scope of the same file.",
    base_rules.BASE_IMPORTED_NAME: "A base name is bound by an import whose "
    "module file declares a class or interface of that name at top level.",
    base_rules.BASE_MODULE_ATTRIBUTE: "A base 'module.Name' uses a module import "
    "binding whose file declares a class or interface of that name at top level.",
    base_rules.JAVA_BASE_TYPE: "A Java extends or implements entry names a "
    "type by Java's lookup order (enclosing and local types, single-type "
    "imports, the package, wildcard imports, then a fully qualified name), "
    "evaluated where the declaration appears.",
}
BASE_RULES = {
    rule_id: register_rule(EvidenceRule(rule_id, "name_matched", text))
    for rule_id, text in _BASE_RULE_TEXT.items()
}
BASE_RULES[scip_bases.SCIP_PYTHON_BASE] = register_rule(
    EvidenceRule(
        scip_bases.SCIP_PYTHON_BASE,
        "resolved",
        "scip-python records, at the last name of a base written in a Python "
        "class statement, a reference to the symbol of exactly one class "
        "declared in the analyzed files: the base as Python's import and name "
        "lookup bind it.",
    )
)
BASE_RULES[scip_bases.SCIP_TYPESCRIPT_BASE] = register_rule(
    EvidenceRule(
        scip_bases.SCIP_TYPESCRIPT_BASE,
        "resolved",
        "scip-typescript records, at the last name of an extends or implements "
        "entry of a TypeScript or JavaScript class or interface, a reference "
        "to the symbol of exactly one class or interface declared in the "
        "analyzed files: the base as the TypeScript compiler binds it.",
    )
)
BASE_RULES[base_rules.RUST_SUPERTRAIT] = register_rule(
    EvidenceRule(
        base_rules.RUST_SUPERTRAIT,
        "resolved",
        "A Rust trait's supertrait (a bound of the trait or of 'where Self:') "
        "names a trait, its path read from the trait's module as a use path "
        "is (after the items and uses of the function bodies around it).",
    )
)
GO_INTERFACE_RULE = register_rule(
    EvidenceRule(
        go_interfaces.GO_INTERFACE_METHOD_SET,
        "name_matched",
        "A Go type (or a pointer to it) declared in the analyzed files "
        "declares, for each method of an interface of the same module (its "
        "own, and those of the interfaces it embeds: of the same module, "
        "'error', or exported standard library interfaces), exactly one "
        "method of that name whose parameter and result types are written "
        "alike once each named type is tied to its package; an unexported "
        "method only in the interface's package. The type IMPLEMENTS the "
        "interface, and each interface method DISPATCHES_TO the type's method.",
    )
)
GO_CALL_VTA_RULE = register_rule(
    EvidenceRule(
        go_callgraph.GO_CALL_VTA,
        "resolved",
        "A Go call through an interface method or a function value links to "
        "each function or method that the pinned golang.org/x/tools call "
        "graph (variable type analysis over the module's SSA form, tests "
        "included) says may be called there.",
    )
)
SCIP_GO_IMPLEMENTATION_RULE = register_rule(
    EvidenceRule(
        scip_implements.SCIP_GO_IMPLEMENTATION,
        "resolved",
        "scip-go, type-checking the package, records an is_implementation "
        "relationship from a named type of the analyzed files to an interface "
        "declared there (the type's method set, pointer receivers and "
        "promoted methods included, has every interface method), or from a "
        "method to an interface method: the type IMPLEMENTS the interface, "
        "and the interface method DISPATCHES_TO the method.",
    )
)
TEMPLATE_FILE_RULE = register_rule(
    EvidenceRule(
        "tree-sitter.repository-contains-template",
        "resolved",
        "The repository has this template file at this path, and the "
        "repository's code executes it.",
    )
)
NAMED_FILE_RULE = register_rule(
    EvidenceRule(
        "tree-sitter.code-names-file",
        "resolved",
        "A string literal in the code is the path of this repository file, "
        "read against the writing file's folder, a folder it packs into the "
        "build or a folder above it (completed: the file adds extensions "
        "to the name).",
    )
)
NAMED_FILES_RULE = register_rule(
    EvidenceRule(
        "tree-sitter.code-packs-files",
        "resolved",
        "A pattern the code packs into its build matches this file.",
    )
)
GO_TYPES_IMPLEMENTATION_RULE = register_rule(
    EvidenceRule(
        go_types_implements.GO_TYPES_IMPLEMENTATION,
        "resolved",
        "go/types (gofacts, type-checking the module): types.Implements says "
        "a named type of the repository, or a pointer to it, implements an "
        "interface the repository declares, in any module of it the type's "
        "module imports (promoted methods, embedded interfaces and identical "
        "signatures as the compiler reads them): the type IMPLEMENTS the "
        "interface, and each interface method DISPATCHES_TO the method the "
        "type's method set selects for it.",
    )
)
SCIP_TYPESCRIPT_IMPLEMENTATION_RULE = register_rule(
    EvidenceRule(
        scip_implements.SCIP_TYPESCRIPT_IMPLEMENTATION,
        "resolved",
        "scip-typescript, type-checking the project, records an "
        "is_implementation relationship from a class method of the analyzed "
        "files to the method it overrides in a class it extends, or "
        "implements from an interface it implements, declared there: the "
        "base or interface method DISPATCHES_TO the method, which a call "
        "bound to the base or interface method can run.",
    )
)
SCIP_PYTHON_IMPLEMENTATION_RULE = register_rule(
    EvidenceRule(
        scip_implements.SCIP_PYTHON_IMPLEMENTATION,
        "resolved",
        "scip-python, type-checking the project with pyright, records an "
        "is_implementation relationship from a class method of the analyzed "
        "files to the method it overrides in a class it extends, or the "
        "protocol method it implements, declared there: the base or protocol "
        "method DISPATCHES_TO the method, which a call bound to the base or "
        "protocol method can run.",
    )
)
TYPESCRIPT_CHECKER_IMPLEMENTATION_RULE = register_rule(
    EvidenceRule(
        "typescript.checker-implementation",
        "resolved",
        "The TypeScript checker gives a class of the analyzed files, through "
        "a type of its implements clause (an interface, or an alias, mapped "
        "or utility type over one: WithContext<Server>, Partial<Server>), a "
        "member declared in the analyzed files that has the name of one of "
        "the class's methods: the member DISPATCHES_TO the method, which a "
        "call bound to the member can run.",
    )
)

TYPESCRIPT_CHECKER_CONVERSION_RULE = register_rule(
    EvidenceRule(
        "typescript.checker-conversion",
        "resolved",
        "The TypeScript checker expects an interface or object type of the "
        "analyzed files where code of the analyzed files puts a value of a "
        "class of the analyzed files (an argument, a return, an initializer, "
        "an assignment, a literal's element, an as or satisfies), and the "
        "class is assignable to it: the class implements the type "
        "structurally, so the type's member DISPATCHES_TO the class method "
        "(its own or inherited) of the member's name.",
    )
)


TYPESCRIPT_CHECKER_PROVIDER_RULE = register_rule(
    EvidenceRule(
        "typescript.checker-di-provider",
        "resolved",
        "A dependency injection provider of the analyzed files, "
        "{provide: TOKEN, useClass: C} (the provider shape NestJS and Angular "
        "share), and a parameter or property declared with an interface or "
        "object type T and decorated @Inject(TOKEN), the same token (a string, "
        "or a const initialized with one, by its text; else the TypeScript "
        "checker's declaration of it): the value injected there is a C, and "
        "where the checker finds C assignable to T, T's member DISPATCHES_TO "
        "C's method (its own or inherited) of the member's name.",
    )
)
TYPESCRIPT_CHECKER_PROPERTY_CALL_RULE = register_rule(
    EvidenceRule(
        "typescript.checker-property-call",
        "resolved",
        "A call through a property (`props.actions.save(...)`) that the "
        "TypeScript checker gives, through any generic or mapped types, an "
        "object literal's property of the analyzed files holding a "
        "function of the analyzed files (`{save}`, `{save: saveDraft}`): "
        "the call CALLS that function.",
    )
)
_CHECKER_RULES = {
    "implements": TYPESCRIPT_CHECKER_IMPLEMENTATION_RULE,
    "conversion": TYPESCRIPT_CHECKER_CONVERSION_RULE,
    "provider": TYPESCRIPT_CHECKER_PROVIDER_RULE,
}


def _checker_members(root, result):
    """``ts_implements.implemented_members`` for the JavaScript and
    TypeScript files whose classes have implements clauses, and the class
    values any analyzed file converts to an interface."""
    from deepthought.analysis.adapters.languages.typescript import (
        implements as ts_implements,
    )

    typescript = (".ts", ".tsx", ".mts", ".cts")
    files = sorted(
        {
            d.file
            for d in result.definitions
            if d.kind == "Class"
            and d.file.endswith(typescript)
            and _has_implements(root, d.file)
        }
    )
    # Any file may convert a class value of the analyzed files to an
    # interface, or call through a property holding a function.
    conversions = sorted(
        {
            c.file
            for c in result.coverage
            if c.status == "analyzed"
            and c.file.endswith(typescript)
            and not c.file.endswith(".d.ts")
        }
    )
    return ts_implements.implemented_members(root, files, conversions=conversions)


def _checker_dispatches(root, result, members=None):
    """(member id, class method id) pairs of ``_checker_members``, and
    {call site id: function ids} of its property calls; none without the
    pinned compiler. ``members``: a Background already running
    ``_checker_members`` for them."""
    methods = {}
    for d in result.definitions:
        if d.kind == "Method":
            name = (d.symbol or "").rpartition(".")[2]
            methods.setdefault((d.file, d.line, name), []).append(d.id)
    try:
        found = _checker_members(root, result) if members is None else members.result()
    except ts_modules.TypeScriptUnavailable:
        return [], {}
    pairs = {}
    calls = _property_calls(
        root, result, [item for item in found if item.kind == "property_call"]
    )
    for item in found:
        if item.kind == "property_call":
            continue
        if item.base.file is None:
            continue
        sources = methods.get((item.file, item.line, item.name), ())
        targets = methods.get((item.base.file, item.base.line, item.name), ())
        if len(sources) == 1 and len(targets) == 1 and sources != targets:
            pair = (targets[0], sources[0])
            # An implements clause names the type; it wins over a conversion.
            if pairs.get(pair) != "implements":
                pairs[pair] = item.kind
    return sorted(pairs.items()), calls


def _property_calls(root, result, found):
    """{call site id: function ids}: the parsed call site spanning each
    property call, and the innermost function or method declaration of
    the name it runs that holds the function's name."""
    from ..scip.calls import _Lines, _to_utf8

    if not found:
        return {}
    lines = _Lines(Path(root).resolve())

    def utf8(file, line, column):
        return _to_utf8(lines.get(file, line), column, "utf-16")

    sites = js_callgraph.call_spans(result, frozenset(), lines)
    declared = defaultdict(list)
    for d in result.definitions:
        if d.kind in {"Function", "Method"}:
            declared[(d.file, (d.symbol or "").rpartition(".")[2])].append(d)
    calls = defaultdict(set)
    for item in found:
        base = item.base
        if base.file is None:
            continue
        site = sites.get(
            (
                item.file,
                item.line,
                utf8(item.file, item.line, item.character),
                item.end_line,
                utf8(item.file, item.end_line, item.end_character),
            )
        )
        if site is None:
            continue
        name = (lines.get(base.file, base.line) or b"")[
            utf8(base.file, base.line, base.character) :
        ]
        name = re.match(rb"[\w$]*", name).group(0).decode("utf-8", "replace")
        holding = [
            d
            for d in declared.get((base.file, name), ())
            if d.line <= base.line <= (d.end_line or d.line)
        ]
        if holding:
            calls[site].add(max(holding, key=lambda d: (d.line, d.column)).id)
    return {site: tuple(sorted(ids)) for site, ids in sorted(calls.items())}


def _has_implements(root, file):
    try:
        return b"implements" in (Path(root) / file).read_bytes()
    except OSError:
        return False


BASE_RULES[base_rules.RUST_IMPL_TRAIT] = register_rule(
    EvidenceRule(
        base_rules.RUST_IMPL_TRAIT,
        "resolved",
        "A Rust 'impl Trait for Type' block: the type's path names a struct, "
        "enum, union or type alias and the trait's path names a trait, each "
        "read from the impl's module as a use path is (after the items and "
        "uses of the function bodies around the impl).",
    )
)


# Call targets read from a compiler-backed SCIP index. Each edge also names
# the indexer that produced it and the digest of the index's receipt.
CALL_RULES.update(
    {
        rule_id: register_rule(EvidenceRule(rule_id, "resolved", text))
        for rule_id, text in {
            scip_calls.SCIP_CALL_OCCURRENCE: "A call site in a file a SCIP "
            "index covers links to the declaration of the symbol the index "
            "records at the start of the callee's last name: the parsed "
            "declaration whose span holds the symbol's SCIP definition and "
            "whose name is the one written there.",
            scip_calls.SCIP_CALL_LOCAL_SYMBOL: "As scip.call-occurrence, for a "
            "symbol the index declares local to the file (a nested function, "
            "a local class or a variable bound to a function).",
            scip_calls.SCIP_CALL_WRAPPED: "A call the index resolves to a "
            "property or variable with no declaration of its own, set on its "
            "line by a call of a wrapper with exactly one function: the "
            "wrapper (a declaration calling one of its own parameters inside "
            "a function it defines) returns a function that calls it, so the "
            "call links to that function.",
            scip_calls.SCIP_CALL_CONSTRUCTOR: "A construction the index "
            "resolves to a class ('new C()'), or to a class and its "
            "constructor together, links to the one constructor the class "
            "declares.",
            scip_calls.SCIP_CALL_OVERLOAD_IMPLEMENTATION: "A call the index "
            "resolves to overload signatures (TypeScript overloads, Python "
            "@overload) links to the one implementation declared beside "
            "them; more than one leaves the call ambiguous.",
            scip_calls.PYRIGHT_CALL_DEFINITION: "A Python call whose SCIP "
            "target is one scip-python is known to get wrong, or that the "
            "index records no occurrence for, links to the declaration "
            "pinned pyright's go-to-definition gives for the callee's last "
            "name.",
            scip_calls.PYRIGHT_CALL_ALIAS: "A Python call through a local "
            "assigned once from a dotted name (`get = console.get_style`, "
            "`S = Segment`) links to the declaration pinned pyright's "
            "go-to-definition gives for that name.",
            scip_calls.PYRIGHT_CALL_CLASS_PARAMETER: "A call of a "
            "classmethod's first parameter (`cls(...)`) links to the class "
            "the method is declared in; pyright types the parameter as that "
            "class but gives it no place.",
        }.items()
    }
)


def _go_dynamic_calls(result, root):
    """{"targets": {call site id: declaration ids}, "instances": {(site,
    declaration): "caller|callee" type argument pairs}, "literals": {call
    site id: ids of the declarations holding the function literals it runs},
    "failures": {package
    directory: error}} from the pinned Go call graph tool, for the Go
    modules of the analyzed files; none without Go modules. The tool is
    required where there are any."""
    packages = go_callgraph.analyzed_packages(result)
    if not packages:
        return {
            "targets": {},
            "instances": {},
            "literals": {},
            "failures": {},
            "without_tests": {},
            "packages": 0,
        }
    calls, failures, without_tests = go_callgraph.analyzed_calls(result, root, packages)
    return {
        "targets": go_callgraph.bind_dynamic_calls(result, calls),
        "instances": go_callgraph.dynamic_call_instances(result, calls),
        "literals": go_callgraph.literal_calls(result, calls),
        "failures": failures,
        "without_tests": without_tests,
        "packages": sum(len(p) for p in packages.values()),
    }


def _bind(result, scip_indexes, root):
    """Call bindings from the indexes, with pyright running for Python
    calls when an index covers a Python file."""
    python = any(
        coverage.file.endswith((".py", ".pyi"))
        for index, _ in scip_indexes
        for coverage in index.coverage
    )
    if not python:
        return bind_calls(result, scip_indexes, root)
    with PyrightDefinitions(root) as pyright:
        return bind_calls(result, scip_indexes, root, pyright)


class _EarlyPointsTo:
    """Jelly's call edges among an analysis's scripts, found on a thread of
    their own: ``outcome(files)`` waits for them and gives ("calls", edges)
    or ("error", why), or None when the run was for other files or stopped
    in a way ``_points_to_calls`` meets itself (a missing tool)."""

    _JELLY_ERRORS = (RuntimeError, OSError, ValueError, subprocess.SubprocessError)

    def __init__(self, result, root):
        import threading

        self.files = js_callgraph.analyzed_scripts(result)
        self.found = None
        self.thread = None
        if self.files:
            self.thread = threading.Thread(
                target=self._run, args=(root,), name="jelly-early", daemon=True
            )
            self.thread.start()

    def _run(self, root):
        try:
            binary = js_callgraph.locate_jelly()
        except Exception:
            return
        try:
            self.found = (
                "calls",
                js_callgraph.points_to_calls(root, self.files, binary),
            )
        except self._JELLY_ERRORS as error:
            self.found = ("error", str(error))
        except Exception:
            pass

    def outcome(self, files):
        if self.thread is None:
            return None
        self.thread.join()
        return self.found if files == self.files else None


def _points_to_calls(result, root, linked, early=None):
    """{"targets": {call site id: declaration ids}, "literals": {call site
    id: ids of the declarations holding the function literals it runs},
    "error": None or why Jelly gave nothing}: the pinned Jelly call graph of the analyzed
    JavaScript and TypeScript files, for the calls not in ``linked``. The
    tool is required where there are any. ``early``: an _EarlyPointsTo
    already running for them."""
    files = js_callgraph.analyzed_scripts(result)
    if not files:
        return {"targets": {}, "literals": {}, "error": None}
    found = None if early is None else early.outcome(files)
    if found is None:
        binary = js_callgraph.locate_jelly()
        try:
            found = ("calls", js_callgraph.points_to_calls(root, files, binary))
        except _EarlyPointsTo._JELLY_ERRORS as error:
            found = ("error", str(error))
    if found[0] == "error":
        return {"targets": {}, "literals": {}, "error": found[1]}
    calls = found[1]
    return {
        "targets": js_callgraph.bind_points_to_calls(result, calls, root, linked),
        "literals": js_callgraph.literal_points_to_calls(result, calls, root, linked),
        "error": None,
    }


def _literal_facts(unlinked_calls, literals, qualified):
    """Record on each unlinked call that a call graph shows running function
    literals where they are written: ``literal_in`` names each literal's
    holding declaration and ``literal_lines`` ("first-last", the same
    order) the lines it spans there."""
    for site_id, held in literals.items():
        node = unlinked_calls.get(site_id)
        if node is None:
            continue
        pairs = set(
            zip(
                node.properties.get("literal_in", ()),
                node.properties.get("literal_lines", ()),
            )
        ) | {(qualified[h], f"{first}-{last}") for h, first, last in held}
        pairs = sorted(pairs)
        node.properties["literal_in"] = [p[0] for p in pairs]
        node.properties["literal_lines"] = [p[1] for p in pairs]


def _call_name(callee):
    """The name a call site calls: the last name of its callee
    (``c.req.param`` calls ``param``)."""
    return callee.rsplit(".", 1)[-1]


def _count(values):
    counts = {}
    for value in values:
        counts[value] = counts.get(value, 0) + 1
    return dict(sorted(counts.items()))


def _evidence(rule):
    return {"evidence_type": rule.evidence_type, "rule_id": rule.rule_id}


# Every key ``_flow`` writes: ``call_facts`` sets these on stored links.
FLOW_KEYS = (
    "result_use",
    "decides",
    "stops_with",
    "forwards",
    "runs_in",
    "caught",
    "value_from",
    "receiver_from",
    "catch_handling",
    "passes",
)


def _flow(site):
    """Where a call's value goes, which of the caller's parameters it
    passes on and which calls run it through a function literal, from the
    syntax around the call: ``result_use``, ``forwards`` and ``runs_in``
    (``CallSite``). Nothing where the parser does not read
    them."""
    found = {}
    if site.result_use is not None:
        found["result_use"] = site.result_use
    if site.decides is not None:
        found["decides"] = site.decides
    if site.stops_with is not None:
        found["stops_with"] = site.stops_with
    if site.forwards:
        found["forwards"] = list(site.forwards)
    if site.runs_in:
        found["runs_in"] = list(site.runs_in)
    if site.caught:
        found["caught"] = site.caught
    if site.value_from:
        found["value_from"] = list(site.value_from)
    if site.receiver_from:
        found["receiver_from"] = list(site.receiver_from)
    if site.catch_handling:
        found["catch_handling"] = site.catch_handling
    if site.passes:
        found["passes"] = list(site.passes)
    return found


def _env_tags(root, field, cache):
    """The environment variables a Go field's tag names (``env:"NAME"``)."""
    if field.file not in cache:
        try:
            cache[field.file] = (
                (Path(root) / field.file)
                .read_text(encoding="utf-8", errors="replace")
                .splitlines()
            )
        except OSError:
            cache[field.file] = []
    lines = cache[field.file]
    if not 0 < field.line <= len(lines):
        return []
    return environment_reads.go_tag_names(lines[field.line - 1])


def _produced(producer):
    """The indexer (``name@version``) and receipt digest behind a call an
    index decided; nothing for the parser's."""
    if producer is None:
        return {}
    if isinstance(producer, str):
        # The pinned TypeScript compiler: no receipt.
        return {"producer": producer}
    return {"producer": producer[0], "receipt": producer[1]}


# An import resolved only to files the run left out of its facts.
TARGET_LEFT_OUT = "target_left_out"


def _within(resolution, analysed):
    """``resolution`` with its links to files outside ``analysed`` dropped;
    unresolved (``TARGET_LEFT_OUT``) when none is left."""
    links = tuple(link for link in resolution.links if link.target_file in analysed)
    if len(links) == len(resolution.links):
        return resolution
    if links:
        return dataclasses.replace(resolution, links=links)
    return dataclasses.replace(
        resolution, status="unresolved", links=(), reason=TARGET_LEFT_OUT
    )


def _unnamed_field_writes(root, coverage):
    """``{language: (types, fields)}`` the plugins' scans of the analyzed
    files find (``contributions.UNNAMED_FIELD_WRITES``); a language with
    no scan is absent, and so is one with a file that could not be read."""
    found = {}
    for languages, scan in unnamed_field_writes():
        for language in languages:
            files = [c for c in coverage if c.language == language]
            if not files:
                continue
            types, fields = set(), set()
            parsers = {}
            try:
                for item in files:
                    if item.status != "analyzed":
                        raise OSError(item.file)
                    content = (Path(root) / item.file).read_bytes()
                    suffix, content = script_source(item.file, content)
                    if suffix not in parsers:
                        parsers[suffix] = make_parser(language, suffix)
                    scan(item.file, parsers[suffix].parse(content), types, fields)
            except OSError:
                continue
            found[language] = (types, fields)
    return found


def _linked_bases(result, base_bindings):
    """{type id: [base type ids]} of the supertypes the bindings link."""
    owners = {item.id: item.owner_id for item in result.supertypes}
    linked = defaultdict(list)
    for binding in base_bindings:
        resolution = binding.resolution
        if resolution.status == "linked":
            linked[owners[resolution.call_id]].append(resolution.target_id)
    return linked


def _wire_names(root, fields, definitions, languages_of, bases_of):
    """``{field id: name}``: the name each field travels under when its
    type is written to a document, as the language plugins read it from the
    declaration (``service_contracts`` ``WIRE_NAMES``: a Go struct tag or
    the field's own name, a serialization alias), for the fields whose
    type a plugin reads. A field the serializer leaves out, or flattens
    into its holder, has none."""
    readers = wire_names()
    if not readers:
        return {}
    by_owner = defaultdict(list)
    for field in fields:
        if not field.within:
            by_owner[field.owner_id].append(field)
    sources, parsers, found = {}, {}, {}

    def parsed(definition):
        """(language, content, tree) of a definition's file, or None."""
        language = languages_of.get(definition.file)
        if language is None:
            return None
        if definition.file not in sources:
            sources[definition.file] = None
            try:
                content = (Path(root) / definition.file).read_bytes()
            except OSError:
                return None
            suffix, content = script_source(definition.file, content)
            key = (language, suffix)
            if key not in parsers:
                try:
                    parsers[key] = make_parser(language, suffix)
                except (LookupError, ValueError, OSError):
                    parsers[key] = None
            parser = parsers[key]
            if parser is not None:
                sources[definition.file] = (language, content, parser.parse(content))
        return sources[definition.file]

    def place(definition, seen):
        """(tree, content, line, bases) of a declaration (``members_for``)."""
        _, content, tree = parsed(definition)
        return (
            tree,
            content,
            definition.line,
            lambda: [
                place(definitions[base], (*seen, base))
                for base in bases_of.get(definition.id, ())
                if base in definitions
                and base not in seen
                and parsed(definitions[base]) is not None
            ],
        )

    for owner_id, held in by_owner.items():
        owner = definitions.get(owner_id)
        source = parsed(owner) if owner is not None else None
        if source is None:
            continue
        language, content, tree = source
        try:
            read = members_for(
                readers,
                language,
                tree,
                content,
                owner.line,
                True,
                place(owner, (owner_id,))[3],
            )
        except (ValueError, IndexError, AttributeError):
            continue
        if read is None:
            continue
        named = {}
        for member, line, name, *_ in read[0]:
            if member is not None and name is not None:
                named[(member, line)] = name
        for field in held:
            name = named.get((field.name, field.line))
            if name is not None:
                found[field.id] = name
    return found


def _writes_complete(unnamed, language, owner, name):
    if language not in unnamed:
        return False
    types, fields = unnamed[language]
    return "*" not in types and owner not in types and name not in fields


@register_tool
class TreeSitterTool(AnalysisTool):
    def __init__(self, repo_path):
        super().__init__(repo_path)
        self._definitions: dict[str, dict] = {}
        self.last_analysis = None
        self.last_reuse = {}
        self.last_scip_report = None

    def _get_metadata(self):
        return ToolMetadata(
            name="tree-sitter",
            version=__version__,
            capabilities={
                ToolCapability.AST_EXTRACTION,
                ToolCapability.SYMBOL_INDEXING,
            },
            supported_languages={
                "c",
                "cpp",
                "csharp",
                "go",
                "java",
                "javascript",
                "php",
                "python",
                "ruby",
                "rust",
                "typescript",
            },
            requires_binary=False,
            binary_name=None,
            performance_class="unmeasured",
        )

    async def check_availability(self):
        return importlib.util.find_spec("tree_sitter") is not None and any(
            importlib.util.find_spec(name) is not None
            for name in (
                "tree_sitter_go",
                "tree_sitter_java",
                "tree_sitter_javascript",
                "tree_sitter_python",
                "tree_sitter_typescript",
            )
        )

    def _index(self, repo_url, languages, file_patterns, skip_patterns):
        import shutil

        from ..scip.indexers import index_for_analysis
        from deepthought.common.scratch import make_directory, remove_abandoned

        remove_abandoned()
        directory = make_directory("deepthought-scip-")
        try:
            # Ingested indexes live in memory; the files are not needed after.
            self.last_scip_report, indexes = index_for_analysis(
                self.repo_path,
                directory,
                repository_id=repo_url,
                languages=None if languages is None else sorted(languages),
                include=file_patterns,
                exclude=skip_patterns,
            )
        finally:
            shutil.rmtree(directory, ignore_errors=True)
        return indexes

    def read_sources(self, repo_url, languages=None, file_patterns=None):
        """Read and parse the workspace as ``analyze`` will, so a caller can
        run this beside other work (the SCIP indexers): ``analyze`` then
        reuses the facts of every file whose bytes did not change
        (analyze_repository keeps the last analysis of the process)."""
        return self._read(repo_url, languages, file_patterns, None, None, {}, {})

    def _read(
        self,
        repo_url,
        languages,
        file_patterns,
        skip_patterns,
        previous,
        reuse,
        sources,
        announce=True,
        signatures=None,
    ):
        return analyze_repository(
            self.repo_path,
            repository_id=repo_url,
            languages=tuple(
                sorted(DEFAULT_LANGUAGES if languages is None else languages)
            ),
            include=("*",) if file_patterns is None else tuple(file_patterns),
            exclude=() if skip_patterns is None else tuple(skip_patterns),
            previous=previous,
            reuse=reuse,
            sources=sources,
            signatures=signatures,
            announce=announce,
        )

    async def analyze(
        self,
        repo_url,
        languages=None,
        file_patterns=None,
        skip_patterns=None,
        previous=None,
        scip_indexes=None,
        packages_directory=None,
    ):
        """Analyze the workspace; ``previous`` is an earlier AnalysisResult.

        Call sites in the files a SCIP index covers take their targets from it
        (``deepthought.analysis.tools.scip.calls``). By default the analysis
        first runs the pinned indexers
        (``deepthought.analysis.tools.scip.indexers.index_for_analysis``) into
        a scratch directory, and a missing or failing indexer stops it; the
        report is kept on ``last_scip_report``. ``scip_indexes`` instead passes
        indexes a caller already ran: pairs of an ingested index (with the
        workspace's file paths) and the digest of its receipt.
        ``packages_directory`` is where the run installs the workspace's
        packages (the indexers' install), handed to the template readers.

        Unchanged files reuse ``previous`` facts (see analyze_repository); the
        output equals a full run. The analysis and reuse counts are kept on
        ``last_analysis`` and ``last_reuse``, outside the published metadata.
        """
        self._packages_directory = packages_directory
        try:
            return await self._analyze(
                repo_url,
                languages,
                file_patterns,
                skip_patterns,
                previous,
                scip_indexes,
            )
        finally:
            # The per-file facts read serve the next run (a save).
            keep_file_facts()

    async def _analyze(
        self, repo_url, languages, file_patterns, skip_patterns, previous, scip_indexes
    ):
        self._definitions = {}
        started = time.monotonic()
        self.last_reuse = {}
        if languages is None or "go" in languages:
            # The Go call graph needs only the packages: it starts now, while
            # the analysis is small, and its stage takes the result.
            go_callgraph.start_early(
                self.repo_path,
                ("*",) if file_patterns is None else tuple(file_patterns),
                () if skip_patterns is None else tuple(skip_patterns),
            )
        # Declarations' sources, read from the same trees as the facts.
        read_sources, read_signatures = {}, {}
        result = self._read(
            repo_url,
            languages,
            file_patterns,
            skip_patterns,
            previous,
            self.last_reuse,
            read_sources,
            announce=False,
            signatures=read_signatures,
        )
        # JavaScript and TypeScript imports, and the calls bound through
        # them, are the TypeScript compiler's.
        result = ts_modules.with_compiler_modules(result, self.repo_path)
        # Tools started now reuse the analysis and the compiler's answer
        # (ts_modules.sharing) instead of asking again.
        announce_analysis()
        # A syntax error in source the language's own parser accepts is the
        # grammar's gap, not broken source.
        result, grammar_gaps_found = grammar_gaps.settled(result, self.repo_path)
        # Jelly needs only the analyzed scripts: it runs while the passes
        # below bind the rest.
        points_to_early = _EarlyPointsTo(result, self.repo_path)
        # So does the TypeScript checker's answer on implemented members.
        checker_early = Background(_checker_members, self.repo_path, result)
        self.last_analysis = result
        self.last_scip_report = None
        if scip_indexes is None and result.status == "failed":
            # Nothing was parsed (no grammars installed): no call to bind.
            scip_indexes = ()
        if scip_indexes is None:
            scip_indexes = self._index(
                repo_url, languages, file_patterns, skip_patterns
            )
        # Preserve the original engine's Repository -> File -> declaration
        # projection. Extraction still belongs to the unchanged SDK parser.
        repository_name = f"{repo_url}::repository"
        nodes = [
            NodeData(
                ["Repository"],
                {
                    "qualified_name": repository_name,
                    "repo_url": repo_url,
                    "name": repo_url,
                    "url": repo_url,
                },
            )
        ]
        relationships = []
        files = {}
        imports = {item.id: item for item in result.imports}
        # Configuration facts (tsconfig paths, package.json entries) steer
        # resolution; they are not imports of their file.
        resolutions = tuple(
            r
            for r in import_rules.resolve_imports(result)
            if r.reason != import_rules.RESOLUTION_CONFIGURATION
        )
        # Imports in files an index covers resolve as the language's own
        # tooling resolves them; external modules name their package.
        languages_by_file = {c.file: c.language for c in result.coverage}
        language_of = {
            item.id: languages_by_file.get(item.file) for item in result.imports
        }
        scip_bound = scip_imports.bind_imports(
            result,
            scip_indexes,
            self.repo_path,
            {r.import_id: r for r in resolutions},
        )
        resolutions = tuple(
            scip_bound[r.import_id][0] if r.import_id in scip_bound else r
            for r in resolutions
        )
        # A file the run left out (a template source, an oversized generated
        # file) has no File node: an import of it is not a link.
        resolutions = tuple(_within(r, languages_by_file) for r in resolutions)
        undisclosed = {}
        for resolution in resolutions:
            if resolution.status != "linked":
                item = imports[resolution.import_id]
                key = (
                    "external_imports"
                    if resolution.reason == scip_imports.EXTERNAL
                    else resolution.status + "_imports"
                )
                undisclosed.setdefault(item.file, {}).setdefault(key, set()).add(
                    item.specifier
                )
        declared_packages = {
            item.file: {item.kind: item.name} for item in result.packages
        }
        # Linguist's rules (and the repository's own linguist-generated
        # attributes) say which files a generator wrote; nothing is parsed
        # when the analysis failed.
        generated = (
            {}
            if result.status == "failed"
            else generated_files(
                self.repo_path,
                [
                    c.file
                    for c in result.coverage
                    if c.status in {"analyzed", "partial"}
                ],
            )
        )
        for coverage in result.coverage:
            file_name = f"{repo_url}::{coverage.file}::file"
            files[coverage.file] = file_name
            nodes.append(
                NodeData(
                    ["File"],
                    {
                        "qualified_name": file_name,
                        "repo_url": repo_url,
                        "path": coverage.file,
                        "file_path": coverage.file,
                        "name": coverage.file,
                        "language": coverage.language,
                        "coverage_status": coverage.status,
                        **(
                            {"file_sha256": coverage.digest}
                            if coverage.digest is not None
                            else {}
                        ),
                        **declared_packages.get(coverage.file, {}),
                        **(
                            {"generated_by": generated[coverage.file]}
                            if coverage.file in generated
                            else {}
                        ),
                        **{
                            key: sorted(values)
                            for key, values in sorted(
                                undisclosed.get(coverage.file, {}).items()
                            )
                        },
                    },
                )
            )
            relationships.append(
                RelationshipData(
                    "CONTAINS",
                    ["Repository"],
                    {"qualified_name": repository_name, "repo_url": repo_url},
                    ["File"],
                    {"qualified_name": file_name, "repo_url": repo_url},
                    _evidence(CONTAINS_RULE),
                )
            )
        sources, changed = _declaration_sources(self.repo_path, result, read_sources)
        del read_sources
        for definition in result.definitions:
            qualified_name = (
                f"{repo_url}::{definition.file}::{definition.symbol}::{definition.id}"
            )
            properties = {
                "qualified_name": qualified_name,
                "repo_url": repo_url,
                "definition_id": definition.id,
                "file_path": definition.file,
                "name": definition.symbol,
                "display_name": definition.symbol,
                "kind": definition.kind,
                "start_line": definition.line,
                "end_line": definition.end_line,
                "column": definition.column,
                "end_column": definition.end_column,
                "coordinate_encoding": definition.coordinate_encoding,
                **({"function_value": True} if definition.function_value else {}),
                **sources.get(definition.id, {}),
            }
            nodes.append(
                NodeData(labels=[definition.kind, "Symbol"], properties=properties)
            )
            relationships.append(
                RelationshipData(
                    "DEFINES",
                    ["File"],
                    {"qualified_name": files[definition.file], "repo_url": repo_url},
                    [definition.kind, "Symbol"],
                    {"qualified_name": qualified_name, "repo_url": repo_url},
                    _evidence(DEFINES_RULE),
                )
            )
        # Each declaration's owner is the innermost other declaration whose span
        # strictly encloses it in the same file.
        owned = set()
        for inner, owner in declaration_owners(result.definitions):
            file = inner.file
            if inner.function_value:
                # The code around a named function literal holds it as a
                # value: what reaches the literal reaches that code.
                relationships.append(
                    RelationshipData(
                        scip_uses.REFERENCES_FUNCTION,
                        ["File"] if owner is None else [owner.kind, "Symbol"],
                        {
                            "qualified_name": files[file]
                            if owner is None
                            else f"{repo_url}::{owner.file}::{owner.symbol}::{owner.id}",
                            "repo_url": repo_url,
                        },
                        [inner.kind, "Symbol"],
                        {
                            "qualified_name": f"{repo_url}::{inner.file}::{inner.symbol}::{inner.id}",
                            "repo_url": repo_url,
                        },
                        {
                            "file_path": file,
                            "line": inner.line,
                            "column": inner.column,
                            "sites": 1,
                            **_evidence(LITERAL_VALUE_RULE),
                        },
                    )
                )
            if owner is None:
                continue
            owned.add(inner.id)
            relationships.append(
                RelationshipData(
                    "CONTAINS",
                    [owner.kind, "Symbol"],
                    {
                        "qualified_name": f"{repo_url}::{owner.file}::{owner.symbol}::{owner.id}",
                        "repo_url": repo_url,
                    },
                    [inner.kind, "Symbol"],
                    {
                        "qualified_name": f"{repo_url}::{inner.file}::{inner.symbol}::{inner.id}",
                        "repo_url": repo_url,
                    },
                    {"line": inner.line, **_evidence(NESTS_RULE)},
                )
            )
        # A Go method is declared outside its type: the type is the
        # receiver's, which the language requires in the same package.
        relationships.extend(
            _go_receiver_links(self.repo_path, result.definitions, owned, repo_url)
        )
        # Tests and fixtures depend on the pytest fixtures they request.
        python_files = {
            c.file: (self.repo_path / c.file).read_text(
                encoding="utf-8", errors="replace"
            )
            for c in result.coverage
            if c.language == "python"
        }
        # The pytest and FastAPI rules read Python's ast, in the newest
        # Python the repository declares; a file it still cannot parse is
        # reported.
        if python_files:
            facts, reader = _kept_ast_facts(self.repo_path, python_files)
        else:
            facts, reader = ast_facts({}), None
        interpreter = ".".join(facts["python"].split(".")[:2])
        unparsed = facts["unparsed"]
        by_line = {
            (d.file, d.line): d
            for d in result.definitions
            if d.kind in {"Function", "Method", "Class"}
        }
        for use in (
            FixtureUse(
                **{
                    **f,
                    "consumer": tuple(f["consumer"]),
                    "fixture": tuple(f["fixture"]),
                }
            )
            for f in facts["fixtures"]
        ):
            consumer = by_line.get(use.consumer)
            fixture = by_line.get(use.fixture)
            if consumer is None or fixture is None:
                continue
            relationships.append(
                RelationshipData(
                    "USES_FIXTURE",
                    [consumer.kind, "Symbol"],
                    {
                        "qualified_name": f"{repo_url}::{consumer.file}::{consumer.symbol}::{consumer.id}",
                        "repo_url": repo_url,
                    },
                    [fixture.kind, "Symbol"],
                    {
                        "qualified_name": f"{repo_url}::{fixture.file}::{fixture.symbol}::{fixture.id}",
                        "repo_url": repo_url,
                    },
                    {
                        "line": use.line,
                        "name": use.name,
                        **_evidence(_FIXTURE_RULES[use.rule]),
                    },
                )
            )
        # Endpoints and routers depend on the FastAPI dependencies they inject.
        references = ScipReferences(result, scip_indexes, self.repo_path)
        for use in dependency_uses(facts["dependencies"], references):
            file, line = use.consumer
            if line is None:
                source = (["File"], files[file])
            else:
                consumer = by_line.get(use.consumer)
                if consumer is None:
                    continue
                source = (
                    [consumer.kind, "Symbol"],
                    f"{repo_url}::{consumer.file}::{consumer.symbol}::{consumer.id}",
                )
            target = use.dependency
            relationships.append(
                RelationshipData(
                    "USES_DEPENDENCY",
                    source[0],
                    {"qualified_name": source[1], "repo_url": repo_url},
                    [target.kind, "Symbol"],
                    {
                        "qualified_name": f"{repo_url}::{target.file}::{target.symbol}::{target.id}",
                        "repo_url": repo_url,
                    },
                    {
                        "line": use.line,
                        "column": use.column,
                        "name": use.name,
                        "injector": use.injector,
                        **({"alias": use.alias} if use.alias else {}),
                        **({"factory": use.factory} if use.factory else {}),
                        **_evidence(DEPENDENCY_RULE),
                        **_produced(references.tool(file)),
                    },
                )
            )
        for resolution in resolutions:
            item = imports[resolution.import_id]
            for link in resolution.links:
                relationships.append(
                    RelationshipData(
                        "IMPORTS",
                        ["File"],
                        {"qualified_name": files[item.file], "repo_url": repo_url},
                        ["File"],
                        {
                            "qualified_name": files[link.target_file],
                            "repo_url": repo_url,
                        },
                        {
                            "import_id": item.id,
                            "specifier": item.specifier,
                            "import_kind": item.kind,
                            "names": list(item.names),
                            "line": item.line,
                            **(
                                {"producer": ts_modules.TYPESCRIPT_TOOL}
                                if link.rule_id == ts_modules.TYPESCRIPT_COMPILER_MODULE
                                else {}
                            ),
                            **_evidence(IMPORT_RULES[link.rule_id]),
                        },
                    )
                )
        packages = {}
        for import_id, (_, found) in sorted(scip_bound.items()):
            item = imports[import_id]
            for package in found:
                name = (
                    f"{repo_url}::{package.ecosystem}-package::"
                    f"{package.name}::{package.version}"
                )
                if name not in packages:
                    packages[name] = package
                    nodes.append(
                        NodeData(
                            ["ExternalPackage"],
                            {
                                "qualified_name": name,
                                "repo_url": repo_url,
                                "name": package.name,
                                "version": package.version,
                                "ecosystem": package.ecosystem,
                            },
                        )
                    )
                relationships.append(
                    RelationshipData(
                        "IMPORTS_PACKAGE",
                        ["File"],
                        {"qualified_name": files[item.file], "repo_url": repo_url},
                        ["ExternalPackage"],
                        {"qualified_name": name, "repo_url": repo_url},
                        {
                            "import_id": item.id,
                            "specifier": item.specifier,
                            "import_kind": item.kind,
                            "names": list(item.names),
                            "modules": list(package.modules),
                            "line": item.line,
                            **_evidence(PACKAGE_RULES[package.rule_id]),
                        },
                    )
                )
        qualified = {
            d.id: f"{repo_url}::{d.file}::{d.symbol}::{d.id}"
            for d in result.definitions
        }
        kinds = {d.id: d.kind for d in result.definitions}
        symbols = {d.id: d.symbol for d in result.definitions}
        sites = {site.id: site for site in result.call_sites}
        call_counts, resolver_counts = {}, {}
        binding = _bind(result, scip_indexes, self.repo_path)
        unlinked_calls = {}
        for resolution in binding.resolutions:
            producer = binding.producers.get(resolution.call_id)
            key = resolution.status + (
                ":" + resolution.reason if resolution.reason else ""
            )
            call_counts[key] = call_counts.get(key, 0) + 1
            # Separately by who decided: the index (its "nothing here"
            # included), pyright for a Python call the index got wrong or
            # missed, or the parser in a file no index covers.
            by_resolver = resolver_counts.setdefault(
                binding.resolver(resolution.call_id), {}
            )
            by_resolver[key] = by_resolver.get(key, 0) + 1
            site = sites[resolution.call_id]
            # Where the callee's name is written: in a member chain over
            # several lines, the line of its own `.name`, not of the chain.
            at_line, at_column = site.callee_at or (site.line, site.column)
            if site.caller_id is None:
                source = (["File"], files[site.file])
            else:
                source = (
                    [kinds[site.caller_id], "Symbol"],
                    qualified[site.caller_id],
                )
            if resolution.status != "linked":
                # The call is a fact of the code even when no rule names its
                # target: kept so that linked and unlinked calls of a name
                # can be counted together.
                call_name = f"{repo_url}::{site.file}::call::{site.id}"
                nodes.append(
                    unlinked_calls.setdefault(
                        site.id,
                        NodeData(
                            ["UnresolvedCall"],
                            {
                                "qualified_name": call_name,
                                "repo_url": repo_url,
                                "call_id": site.id,
                                "callee": site.callee,
                                "name": _call_name(site.callee),
                                "call_kind": site.kind,
                                "file_path": site.file,
                                "line": at_line,
                                "column": at_column,
                                "end_line": site.end_line,
                                "end_column": site.end_column,
                                "status": resolution.status,
                                # Which resolver left it unlinked, and why.
                                "resolver": binding.resolver(resolution.call_id),
                                **_produced(producer),
                                **(
                                    {"reason": resolution.reason}
                                    if resolution.reason
                                    else {}
                                ),
                                **(
                                    {
                                        "callee_read_line": site.callee_read[0],
                                        "callee_read_name": site.callee_read[1],
                                    }
                                    if site.callee_read
                                    else {}
                                ),
                                **(
                                    {
                                        "candidates": [
                                            qualified[c] for c in resolution.candidates
                                        ]
                                    }
                                    if resolution.candidates
                                    else {}
                                ),
                            },
                        ),
                    )
                )
                relationships.append(
                    RelationshipData(
                        "HAS_UNRESOLVED_CALL",
                        source[0],
                        {"qualified_name": source[1], "repo_url": repo_url},
                        ["UnresolvedCall"],
                        {"qualified_name": call_name, "repo_url": repo_url},
                        {
                            "line": at_line,
                            **(
                                {"value_from": list(site.value_from)}
                                if site.value_from
                                else {}
                            ),
                            **(
                                {"receiver_from": list(site.receiver_from)}
                                if site.receiver_from
                                else {}
                            ),
                            **(
                                {"result_use": site.result_use}
                                if site.result_use
                                else {}
                            ),
                            # A branch on what a library call answered is
                            # a check of the caller's, linked or not.
                            **({"decides": site.decides} if site.decides else {}),
                            **(
                                {"stops_with": site.stops_with}
                                if site.stops_with
                                else {}
                            ),
                            **_evidence(UNLINKED_CALL_RULE),
                        },
                    )
                )
                continue
            relationships.append(
                RelationshipData(
                    "CALLS",
                    source[0],
                    {"qualified_name": source[1], "repo_url": repo_url},
                    [kinds[resolution.target_id], "Symbol"],
                    {
                        "qualified_name": qualified[resolution.target_id],
                        "repo_url": repo_url,
                    },
                    {
                        "call_id": site.id,
                        **_flow(site),
                        "callee": site.callee,
                        "name": _call_name(site.callee),
                        "call_kind": site.kind,
                        "line": at_line,
                        "column": at_column,
                        **_produced(producer),
                        **_evidence(CALL_RULES[resolution.rule_id]),
                    },
                )
            )
        use_counts = {}
        uses, fields, values = (
            scip_uses.bind_uses(result, scip_indexes, self.repo_path)
            if scip_indexes
            else ((), (), ())
        )
        field_names = {}
        value_names = {}
        # Fields whose every write names them, so the index holds all of
        # them: those of a language whose plugin scans for the writes that
        # name no field, outside what the scan found (``contributions``).
        unnamed = _unnamed_field_writes(self.repo_path, result.coverage)
        languages_of = {c.file: c.language for c in result.coverage}
        base_bindings = list(
            scip_bases.bind_supertypes(
                result, base_rules.resolve_supertypes(result), references
            )
        )
        travels_as = _wire_names(
            self.repo_path,
            fields,
            {d.id: d for d in result.definitions},
            languages_of,
            _linked_bases(result, base_bindings),
        )
        environment_nodes = {}
        line_cache = {}
        for field in fields:
            owner = qualified[field.owner_id]
            # A member of a type written in place is named by its path.
            symbol = ".".join((symbols[field.owner_id], *field.within, field.name))
            name = f"{repo_url}::{field.file}::{symbol}::{field.id}"
            field_names[field.id] = name
            nodes.append(
                NodeData(
                    ["Field", "Symbol"],
                    {
                        "qualified_name": name,
                        "repo_url": repo_url,
                        "definition_id": field.id,
                        "file_path": field.file,
                        "name": symbol,
                        "display_name": symbol,
                        "kind": "Field",
                        "start_line": field.line,
                        "end_line": field.line,
                        "column": field.column,
                        "end_column": field.column + len(field.name.encode()),
                        "coordinate_encoding": "utf-8",
                        "native_id": field.native_id,
                        **(
                            {"wire_name": travels_as[field.id]}
                            if field.id in travels_as
                            else {}
                        ),
                        **_produced(field.producer),
                        **(
                            {"writes_complete": True}
                            if _writes_complete(
                                unnamed,
                                languages_of.get(field.file),
                                symbols[field.owner_id].rsplit(".", 1)[-1],
                                field.name,
                            )
                            else {}
                        ),
                    },
                )
            )
            # A Go field filled from an environment variable by its tag:
            # its readers read the variable.
            if field.file.endswith(".go"):
                for variable in _env_tags(self.repo_path, field, line_cache):
                    environment = environment_name(repo_url, variable)
                    environment_nodes.setdefault(
                        environment,
                        NodeData(
                            ["EnvironmentVariable"],
                            {
                                "qualified_name": environment,
                                "repo_url": repo_url,
                                "name": variable,
                                "display_name": variable,
                            },
                        ),
                    )
                    relationships.append(
                        RelationshipData(
                            "READS_ENV",
                            ["Field", "Symbol"],
                            {"qualified_name": name, "repo_url": repo_url},
                            ["EnvironmentVariable"],
                            {"qualified_name": environment, "repo_url": repo_url},
                            {
                                "line": field.line,
                                "column": field.column,
                                "file_path": field.file,
                                "function": "struct tag",
                                **_evidence(ENV_TAG_RULE),
                            },
                        )
                    )
            # A type contains its fields, as it contains its methods.
            relationships.append(
                RelationshipData(
                    "CONTAINS",
                    [kinds[field.owner_id], "Symbol"],
                    {"qualified_name": owner, "repo_url": repo_url},
                    ["Field", "Symbol"],
                    {"qualified_name": name, "repo_url": repo_url},
                    {"line": field.line, **_evidence(FIELD_RULE)},
                )
            )
        nodes.extend(environment_nodes[k] for k in sorted(environment_nodes))
        # Module-level values, defined by their files as declarations are.
        for value in values:
            name = f"{repo_url}::{value.file}::{value.name}::{value.id}"
            value_names[value.id] = name
            nodes.append(
                NodeData(
                    ["Value", "Symbol"],
                    {
                        "qualified_name": name,
                        "repo_url": repo_url,
                        "definition_id": value.id,
                        "file_path": value.file,
                        "name": value.name,
                        "display_name": value.name,
                        "kind": "Value",
                        "start_line": value.line,
                        "end_line": value.line,
                        "column": value.column,
                        "end_column": value.column + len(value.name.encode()),
                        "coordinate_encoding": "utf-8",
                        "native_id": value.native_id,
                        **_produced(value.producer),
                    },
                )
            )
            relationships.append(
                RelationshipData(
                    "DEFINES",
                    ["File"],
                    {"qualified_name": files[value.file], "repo_url": repo_url},
                    ["Value", "Symbol"],
                    {"qualified_name": name, "repo_url": repo_url},
                    {"line": value.line, **_evidence(VALUE_RULE)},
                )
            )

        def endpoint(identifier, file):
            if identifier is None:
                return (["File"], files[file])
            if identifier in field_names:
                return (["Field", "Symbol"], field_names[identifier])
            if identifier in value_names:
                return (["Value", "Symbol"], value_names[identifier])
            return ([kinds[identifier], "Symbol"], qualified[identifier])

        for use in uses:
            use_counts[use.kind] = use_counts.get(use.kind, 0) + 1
            source = endpoint(use.source_id, use.file)
            target = endpoint(use.target_id, use.file)
            relationships.append(
                RelationshipData(
                    use.kind,
                    source[0],
                    {"qualified_name": source[1], "repo_url": repo_url},
                    target[0],
                    {"qualified_name": target[1], "repo_url": repo_url},
                    {
                        # A member dispatching to a function is not used at
                        # a line of its own: the keyed entry giving it the
                        # function is where it is passed.
                        **(
                            {"passed_at": f"{use.file}:{use.line}"}
                            if use.kind == scip_uses.DISPATCHES_TO
                            else {
                                "file_path": use.file,
                                "line": use.line,
                                "column": use.column,
                            }
                        ),
                        "sites": use.sites,
                        **({"lines": list(use.lines)} if use.sites > 1 else {}),
                        **({"returned": True} if use.returned else {}),
                        **({"decides": use.decides} if use.decides else {}),
                        **({"stops_with": use.stops_with} if use.stops_with else {}),
                        **({"empty_sites": use.empty_sites} if use.empty_sites else {}),
                        **_produced(use.producer),
                        **_evidence(USE_RULES[use.kind]),
                    },
                )
            )
        # Declarations using an external package's symbols: a plan that
        # replaces the library reaches the code using it, not only the file
        # importing it.
        package_names = {(p.ecosystem, p.name): n for n, p in packages.items()}
        package_uses = (
            scip_uses.bind_package_uses(
                result, scip_indexes, self.repo_path, fields, values
            )
            if scip_indexes
            else ()
        )
        for use in package_uses:
            name = package_names.get((use.ecosystem, use.package))
            if name is None:
                name = (
                    f"{repo_url}::{use.ecosystem}-package::{use.package}::{use.version}"
                )
                package_names[(use.ecosystem, use.package)] = name
                nodes.append(
                    NodeData(
                        ["ExternalPackage"],
                        {
                            "qualified_name": name,
                            "repo_url": repo_url,
                            "name": use.package,
                            "version": use.version,
                            "ecosystem": use.ecosystem,
                        },
                    )
                )
            source = endpoint(use.source_id, use.file)
            relationships.append(
                RelationshipData(
                    scip_uses.USES_PACKAGE,
                    source[0],
                    {"qualified_name": source[1], "repo_url": repo_url},
                    ["ExternalPackage"],
                    {"qualified_name": name, "repo_url": repo_url},
                    {
                        "file_path": use.file,
                        "line": use.line,
                        "column": use.column,
                        "sites": use.sites,
                        "symbols": list(use.symbols[:_SYMBOLS]),
                        **({"lines": list(use.lines)} if use.sites > 1 else {}),
                        **(
                            {"symbols_total": len(use.symbols)}
                            if len(use.symbols) > _SYMBOLS
                            else {}
                        ),
                        **_produced(use.producer),
                        **_evidence(PACKAGE_USE_RULE),
                    },
                )
            )
        if package_uses:
            use_counts[scip_uses.USES_PACKAGE] = len(package_uses)
        named_types = signature_types(
            result, scip_indexes, self.repo_path, read_signatures
        )
        del read_signatures
        for fact in named_types:
            relationships.append(
                RelationshipData(
                    "SIGNATURE_USES",
                    [kinds[fact.definition_id], "Symbol"],
                    {
                        "qualified_name": qualified[fact.definition_id],
                        "repo_url": repo_url,
                    },
                    [kinds[fact.type_id], "Symbol"],
                    {"qualified_name": qualified[fact.type_id], "repo_url": repo_url},
                    {
                        "line": fact.line,
                        "column": fact.column,
                        "roles": list(fact.roles),
                        **_evidence(SIGNATURE_TYPE_RULE),
                    },
                )
            )
        bases = {item.id: item for item in result.supertypes}
        base_counts = {}
        for base_binding in base_bindings:
            resolution = base_binding.resolution
            key = resolution.status + (
                ":" + resolution.reason if resolution.reason else ""
            )
            base_counts[key] = base_counts.get(key, 0) + 1
            if resolution.status != "linked":
                continue
            item = bases[resolution.call_id]
            relationships.append(
                RelationshipData(
                    "INHERITS_FROM",
                    [kinds[item.owner_id], "Symbol"],
                    {"qualified_name": qualified[item.owner_id], "repo_url": repo_url},
                    [kinds[resolution.target_id], "Symbol"],
                    {
                        "qualified_name": qualified[resolution.target_id],
                        "repo_url": repo_url,
                    },
                    {
                        "supertype_id": item.id,
                        "base": item.name,
                        "heritage": item.kind,
                        "line": item.line,
                        "column": item.column,
                        **_produced(base_binding.producer),
                        **_evidence(BASE_RULES[resolution.rule_id]),
                    },
                )
            )
        impls = {item.id: item for item in result.impls}
        for resolution in base_rules.resolve_rust_impls(result):
            if resolution.trait is None:
                continue
            item = impls[resolution.impl_id]
            if resolution.type.status != "linked":
                key = (
                    "type_"
                    + resolution.type.status
                    + (":" + resolution.type.reason if resolution.type.reason else "")
                )
            else:
                key = resolution.trait.status + (
                    ":" + resolution.trait.reason if resolution.trait.reason else ""
                )
            base_counts[key] = base_counts.get(key, 0) + 1
            if key != "linked":
                continue
            owner, trait = resolution.type.target_id, resolution.trait.target_id
            relationships.append(
                RelationshipData(
                    "INHERITS_FROM",
                    [kinds[owner], "Symbol"],
                    {"qualified_name": qualified[owner], "repo_url": repo_url},
                    [kinds[trait], "Symbol"],
                    {"qualified_name": qualified[trait], "repo_url": repo_url},
                    {
                        "impl_id": item.id,
                        "base": item.trait,
                        "heritage": "impl",
                        "line": item.line,
                        "column": item.column,
                        **_evidence(BASE_RULES[base_rules.RUST_IMPL_TRAIT]),
                    },
                )
            )
        # scip-go's implementations for the files it covers; the method-set
        # rule only where scip-go records nothing it could.
        recorded = scip_implements.bind_implementations(result, references)
        # The type checker's own answer over every module; the method-set
        # rule only for files it could not check, and for interfaces
        # declared inside a function (gofacts reads package-level types).
        typed = go_types_implements.collect(self.repo_path, result)
        # Template files the code runs, and the fields and methods they read
        # off the data it hands them (each language plugin's readers).
        template_reads, template_runs, template_unbound = [], [], 0
        for read_templates in template_readers():
            reads, runs, unbound = read_templates(
                self.repo_path,
                result,
                fields,
                packages_directory=getattr(self, "_packages_directory", None),
            )
            template_reads.extend(reads)
            template_runs.extend(runs)
            template_unbound += unbound

        def template_file(path, language="template", rule=TEMPLATE_FILE_RULE):
            """The File node of a template file the code runs (or of another
            file it names, with ``language`` None), added when no language
            tool reads it; None when it cannot be read."""
            if path not in files:
                try:
                    digest = sha256((self.repo_path / path).read_bytes())
                except OSError:
                    return None
                files[path] = f"{repo_url}::{path}::file"
                nodes.append(
                    NodeData(
                        ["File"],
                        {
                            "qualified_name": files[path],
                            "repo_url": repo_url,
                            "path": path,
                            "file_path": path,
                            "name": path,
                            **({"language": language} if language else {}),
                            "file_sha256": digest.hexdigest(),
                        },
                    )
                )
                relationships.append(
                    RelationshipData(
                        "CONTAINS",
                        ["Repository"],
                        {"qualified_name": repository_name, "repo_url": repo_url},
                        ["File"],
                        {"qualified_name": files[path], "repo_url": repo_url},
                        _evidence(rule),
                    )
                )
            return files[path]

        for run in template_runs:
            template = template_file(run.file)
            if template is None:
                template_unbound += 1
                continue
            relationships.append(
                RelationshipData(
                    "CALLS",
                    [kinds[run.caller], "Symbol"],
                    {"qualified_name": qualified[run.caller], "repo_url": repo_url},
                    ["File"],
                    {"qualified_name": template, "repo_url": repo_url},
                    {
                        "line": run.line,
                        "column": run.column,
                        **_evidence(run.rule),
                    },
                )
            )
        for read in template_reads:
            if template_file(read.file) is None:
                template_unbound += 1
                continue
            if read.kind == "Field":
                kind, target_labels = "READS_FIELD", ["Field", "Symbol"]
                target = field_names[read.target]
            else:
                kind, target_labels = "CALLS", [kinds[read.target], "Symbol"]
                target = qualified[read.target]
            relationships.append(
                RelationshipData(
                    kind,
                    ["File"],
                    {"qualified_name": files[read.file], "repo_url": repo_url},
                    target_labels,
                    {"qualified_name": target, "repo_url": repo_url},
                    {
                        "file_path": read.file,
                        "line": read.line,
                        "column": read.column,
                        **_evidence(read.rule),
                    },
                )
            )
        # Repository files the code names by path (migration lists, SQL
        # and template files, assets, configuration loads), from the
        # definition that writes the name.
        holders = defaultdict(list)
        for definition in result.definitions:
            holders[definition.file].append(definition)
        for named in file_names.resolve(self.repo_path, result.coverage):
            target = template_file(named.target, None, NAMED_FILE_RULE)
            if target is None:
                continue
            holding = [
                d
                for d in holders.get(named.file, ())
                if d.line <= named.line <= (d.end_line or d.line) and d.id in qualified
            ]
            if holding:
                holder = max(holding, key=lambda d: (d.line, d.column))
                source = ([kinds[holder.id], "Symbol"], qualified[holder.id])
            elif named.file in files:
                source = (["File"], files[named.file])
            else:
                continue
            rule = NAMED_FILES_RULE if named.kind == "pattern" else NAMED_FILE_RULE
            relationships.append(
                RelationshipData(
                    "NAMES_FILE",
                    source[0],
                    {"qualified_name": source[1], "repo_url": repo_url},
                    ["File"],
                    {"qualified_name": target, "repo_url": repo_url},
                    {
                        "file_path": named.file,
                        "line": named.line,
                        "column": named.column,
                        "text": named.text,
                        "base": named.base,
                        "completed": named.completed,
                        **_evidence(rule),
                    },
                )
            )
        declared = {d.id: d for d in result.definitions}
        implementations = [
            item
            for item in go_interfaces.resolve_go_implementations(result)
            if (item.type_id, item.interface_id) not in recorded.producers
            and (
                declared[item.type_id].file not in typed.checked
                or "." in declared[item.interface_id].symbol
            )
            and recorded.method_set_stands(
                declared[item.type_id], declared[item.interface_id]
            )
        ]
        implemented = (
            [
                (pair, GO_INTERFACE_RULE, None)
                for pair in sorted((i.type_id, i.interface_id) for i in implementations)
            ]
            + [
                (pair, SCIP_GO_IMPLEMENTATION_RULE, recorded.producers[pair])
                for pair in recorded.implements
            ]
            + [
                (pair, GO_TYPES_IMPLEMENTATION_RULE, None)
                for pair in typed.implements
                if pair not in recorded.producers
            ]
        )
        for (type_id, interface_id), rule, producer in implemented:
            relationships.append(
                RelationshipData(
                    "IMPLEMENTS",
                    [kinds[type_id], "Symbol"],
                    {"qualified_name": qualified[type_id], "repo_url": repo_url},
                    [kinds[interface_id], "Symbol"],
                    {"qualified_name": qualified[interface_id], "repo_url": repo_url},
                    {**_evidence(rule), **_produced(producer)},
                )
            )
        # A call of an interface method can run the method each implementing
        # type declares: the interface method dispatches to it.
        dispatched = (
            [
                (pair, GO_INTERFACE_RULE, None)
                for pair in sorted(
                    {
                        pair
                        for item in implementations
                        for pair in item.methods
                        if pair not in recorded.producers
                    }
                )
            ]
            + [
                (pair, SCIP_GO_IMPLEMENTATION_RULE, recorded.producers[pair])
                for pair in recorded.dispatches
            ]
            + [
                (pair, GO_TYPES_IMPLEMENTATION_RULE, None)
                for pair in typed.dispatches
                if pair not in recorded.producers
            ]
            + [
                (pair, SCIP_TYPESCRIPT_IMPLEMENTATION_RULE, recorded.producers[pair])
                for pair in recorded.typescript_dispatches
            ]
            + [
                (pair, SCIP_PYTHON_IMPLEMENTATION_RULE, recorded.producers[pair])
                for pair in recorded.python_dispatches
            ]
        )
        # What the TypeScript checker gives a class through an implements
        # clause that names an alias or a mapped type over an interface,
        # which the index does not record.
        indexed = set(recorded.typescript_dispatches)
        checker_pairs, checker_calls = _checker_dispatches(
            self.repo_path, result, checker_early
        )
        dispatched += [
            (
                pair,
                _CHECKER_RULES[kind],
                ts_modules.TYPESCRIPT_TOOL,
            )
            for pair, kind in checker_pairs
            if pair not in indexed
        ]
        for (interface_method, method), rule, producer in dispatched:
            relationships.append(
                RelationshipData(
                    "DISPATCHES_TO",
                    [kinds[interface_method], "Symbol"],
                    {
                        "qualified_name": qualified[interface_method],
                        "repo_url": repo_url,
                    },
                    [kinds[method], "Symbol"],
                    {"qualified_name": qualified[method], "repo_url": repo_url},
                    {**_evidence(rule), **_produced(producer)},
                )
            )
        # Which families a deterministic resolver linked, per language: the
        # index for the calls it decided, the TypeScript compiler for the
        # imports it resolved or left unlinked and the calls bound through
        # them, the parser's rules for the rest.
        call_producers = {key: value[0] for key, value in binding.producers.items()}
        for r in binding.resolutions:
            # The index's own calls carry its rules, never these.
            if r.call_id in binding.compiler_kept or (r.rule_id or "").startswith(
                "typescript."
            ):
                call_producers[r.call_id] = ts_modules.TYPESCRIPT_TOOL
        coverage_records = edge_coverage(
            result,
            f"tree-sitter@{__version__}",
            (
                [(site.id, site.file) for site in result.call_sites],
                {r.call_id: r.status for r in binding.resolutions},
                call_producers,
                {r.call_id: r.reason for r in binding.resolutions if r.reason},
            ),
            (
                [(r.import_id, imports[r.import_id].file) for r in resolutions],
                {r.import_id: r.status for r in resolutions},
                {
                    r.import_id: ts_modules.TYPESCRIPT_TOOL
                    for r in resolutions
                    if r.reason in ts_modules.COMPILER_REASONS
                    or any(
                        link.rule_id == ts_modules.TYPESCRIPT_COMPILER_MODULE
                        for link in r.links
                    )
                },
                {r.import_id: r.reason for r in resolutions if r.reason},
            ),
        )
        for record in coverage_records:
            nodes.append(
                NodeData(
                    ["EdgeCoverage"],
                    {
                        "qualified_name": f"{repo_url}::edge-coverage::"
                        f"{record.family}::{record.language}",
                        "repo_url": repo_url,
                        **{
                            key: value
                            for key, value in record.to_dict().items()
                            if value is not None
                        },
                    },
                )
            )
        go_dynamic = _go_dynamic_calls(result, self.repo_path)
        # A call that runs a function literal runs code of the declaration
        # the literal is written in; a flow through that declaration holds
        # it, so the call is no blind spot there.
        _literal_facts(unlinked_calls, go_dynamic["literals"], qualified)
        for site_id, targets in go_dynamic["targets"].items():
            site = sites[site_id]
            source = (
                (["File"], files[site.file])
                if site.caller_id is None
                else ([kinds[site.caller_id], "Symbol"], qualified[site.caller_id])
            )
            for target in targets:
                relationships.append(
                    RelationshipData(
                        "CALLS",
                        source[0],
                        {"qualified_name": source[1], "repo_url": repo_url},
                        [kinds[target], "Symbol"],
                        {"qualified_name": qualified[target], "repo_url": repo_url},
                        {
                            "call_id": site.id,
                            **_flow(site),
                            "callee": site.callee,
                            "name": _call_name(site.callee),
                            "call_kind": site.kind,
                            "line": site.line,
                            "column": site.column,
                            "dispatch": "vta",
                            **(
                                {"instances": instances}
                                if (
                                    instances := go_dynamic["instances"].get(
                                        (site_id, target)
                                    )
                                )
                                else {}
                            ),
                            "producer": go_callgraph.GO_CALLGRAPH_TOOL,
                            **_evidence(GO_CALL_VTA_RULE),
                        },
                    )
                )
        # NestJS: a call through an injected property runs the provided
        # class's method, beside what the call itself links to.
        injected = ts_modules.injected_calls(result)
        for site_id, targets in sorted(injected.items()):
            site = sites[site_id]
            for target in targets:
                relationships.append(
                    RelationshipData(
                        "CALLS",
                        [kinds[site.caller_id], "Symbol"],
                        {
                            "qualified_name": qualified[site.caller_id],
                            "repo_url": repo_url,
                        },
                        [kinds[target], "Symbol"],
                        {"qualified_name": qualified[target], "repo_url": repo_url},
                        {
                            "call_id": site.id,
                            **_flow(site),
                            "callee": site.callee,
                            "name": _call_name(site.callee),
                            "call_kind": site.kind,
                            "line": site.line,
                            "column": site.column,
                            "dispatch": "nest-injection",
                            "producer": ts_modules.TYPESCRIPT_TOOL,
                            **_evidence(NEST_INJECTED_CALL_RULE),
                        },
                    )
                )
        # Calls through a property holding a function, as the TypeScript
        # checker reads them back through generic and mapped types.
        linked_to = {
            r.call_id: r.target_id for r in binding.resolutions if r.status == "linked"
        }
        for site_id, targets in checker_calls.items():
            site = sites[site_id]
            if site.caller_id is None:
                continue
            for target in targets:
                if linked_to.get(site_id) == target:
                    continue
                relationships.append(
                    RelationshipData(
                        "CALLS",
                        [kinds[site.caller_id], "Symbol"],
                        {
                            "qualified_name": qualified[site.caller_id],
                            "repo_url": repo_url,
                        },
                        [kinds[target], "Symbol"],
                        {"qualified_name": qualified[target], "repo_url": repo_url},
                        {
                            "call_id": site.id,
                            **_flow(site),
                            "callee": site.callee,
                            "name": _call_name(site.callee),
                            "call_kind": site.kind,
                            "line": site.line,
                            "column": site.column,
                            "dispatch": "property-value",
                            "producer": ts_modules.TYPESCRIPT_TOOL,
                            **_evidence(TYPESCRIPT_CHECKER_PROPERTY_CALL_RULE),
                        },
                    )
                )
        # Calls through function values: what Jelly's points-to analysis
        # says may run where no other rule links the call.
        points_to = _points_to_calls(
            result,
            self.repo_path,
            early=points_to_early,
            linked={
                r.call_id
                for r in binding.resolutions
                if r.status == "linked" or r.reason in js_callgraph.DECIDED_REASONS
            },
        )
        _literal_facts(unlinked_calls, points_to["literals"], qualified)
        for site_id, targets in points_to["targets"].items():
            site = sites[site_id]
            source = (
                (["File"], files[site.file])
                if site.caller_id is None
                else ([kinds[site.caller_id], "Symbol"], qualified[site.caller_id])
            )
            for target in targets:
                relationships.append(
                    RelationshipData(
                        "CALLS",
                        source[0],
                        {"qualified_name": source[1], "repo_url": repo_url},
                        [kinds[target], "Symbol"],
                        {"qualified_name": qualified[target], "repo_url": repo_url},
                        {
                            "call_id": site.id,
                            **_flow(site),
                            "callee": site.callee,
                            "name": _call_name(site.callee),
                            "call_kind": site.kind,
                            "line": site.line,
                            "column": site.column,
                            "dispatch": "points-to",
                            "producer": js_callgraph.JELLY_TOOL,
                            **_evidence(JS_CALL_POINTS_TO_RULE),
                        },
                    )
                )
        # Python calls through a parameter: the functions callers pass to it.
        parameter_values = python_value_calls.parameter_calls(
            result,
            facts["parameters"],
            references,
            {
                r.call_id: r.target_id
                for r in binding.resolutions
                if r.status == "linked"
            },
            {r.call_id for r in binding.resolutions if r.status == "linked"},
        )
        for site_id, targets in parameter_values.items():
            site = sites[site_id]
            source = (
                (["File"], files[site.file])
                if site.caller_id is None
                else ([kinds[site.caller_id], "Symbol"], qualified[site.caller_id])
            )
            for target in targets:
                relationships.append(
                    RelationshipData(
                        "CALLS",
                        source[0],
                        {"qualified_name": source[1], "repo_url": repo_url},
                        [kinds[target], "Symbol"],
                        {"qualified_name": qualified[target], "repo_url": repo_url},
                        {
                            "call_id": site.id,
                            **_flow(site),
                            "callee": site.callee,
                            "name": _call_name(site.callee),
                            "call_kind": site.kind,
                            "line": site.line,
                            "column": site.column,
                            "dispatch": "parameter",
                            **_evidence(PYTHON_CALL_PARAMETER_VALUE_RULE),
                        },
                    )
                )
        status_counts = dict.fromkeys(("linked", "ambiguous", "unresolved"), 0)
        for resolution in resolutions:
            status_counts[resolution.status] += 1
        artifact = result.plain_fields(
            "coverage", "diagnostics", "analyzer_versions", "capabilities"
        )
        # What an indexer ran without, so the reason of its unlinked calls
        # is on the record (``indexers.DEPENDENCIES_UNAVAILABLE``).
        diagnostics = artifact["diagnostics"] + [
            {"code": d.code, "message": d.message, "file": d.file, "line": d.line}
            for index, _ in scip_indexes
            for d in index.diagnostics
            if d.code == "dependencies_unavailable"
        ]
        metadata = ToolExecutionMetadata(
            tool_name=self.metadata.name,
            tool_version=self.metadata.version,
            execution_time_seconds=time.monotonic() - started,
            languages_processed=sorted({c.language for c in result.coverage}),
            files_processed=len(result.coverage),
            errors=[grammar_gaps.diagnostic_text(d) for d in diagnostics]
            if result.status == "failed"
            else [],
            warnings=(
                [grammar_gaps.diagnostic_text(d) for d in diagnostics]
                + [
                    f"python_ast_unparsed: {file}: Python {interpreter}'s ast cannot "
                    f"parse it ({error}), so no pytest fixture or FastAPI dependency "
                    "is read from it"
                    for file, error in unparsed.items()
                ]
                + [
                    f"python_interpreter_unavailable: {error}"
                    for error in (reader.errors if reader else ())
                ]
                if result.status != "failed"
                else []
            )
            + [
                f"go call graph: package {directory} not loaded: {error}"
                for directory, error in sorted(go_dynamic["failures"].items())
            ]
            + [
                f"go call graph: package {directory} {why}"
                for directory, why in sorted(go_dynamic["without_tests"].items())
            ]
            + ([f"jelly_failed: {points_to['error']}"] if points_to["error"] else [])
            + [grammar_gaps.diagnostic_text(gap) for gap in grammar_gaps_found],
            custom_metrics={
                "analysis_status": result.status,
                "model_tokens": 0,
                "snapshot_id": result.snapshot_id,
                "repository_id": result.repository_id,
                "coverage": artifact["coverage"],
                "diagnostics": diagnostics,
                "analyzer_versions": artifact["analyzer_versions"],
                "capabilities": artifact["capabilities"],
                # Unlinked calls are stored as UnresolvedCall nodes.
                "unresolved_call_sites": True,
                # Members template files read, calls running a template
                # file, and those found but tied to no declaration.
                "template_reads": len(template_reads),
                "template_runs": len(template_runs),
                "template_unbound": template_unbound,
                "source_facts_schema_version": result.schema_version,
                "import_resolution": status_counts,
                # Of those, the imports an index decided, by language.
                "scip_imports": {
                    language: _count(
                        r.reason or r.status
                        for key, (r, _) in scip_bound.items()
                        if language_of[key] == language
                    )
                    for language in sorted({language_of[key] for key in scip_bound})
                },
                "external_packages": len(packages),
                "call_resolution": dict(sorted(call_counts.items())),
                "call_resolution_by_resolver": {
                    resolver: dict(sorted(counts.items()))
                    for resolver, counts in sorted(resolver_counts.items())
                },
                "supertype_resolution": dict(sorted(base_counts.items())),
                "go_dynamic_calls": {
                    "sites": len(go_dynamic["targets"]),
                    "edges": sum(len(t) for t in go_dynamic["targets"].values()),
                    "packages": go_dynamic["packages"],
                    "failed_packages": go_dynamic["failures"],
                    "without_tests": go_dynamic["without_tests"],
                },
                "scip_uses": dict(sorted(use_counts.items())),
                "scip_fields": len(fields),
                "scip_values": len(values),
                "signature_types": len(named_types),
                "js_points_to_calls": {
                    "sites": len(points_to["targets"]),
                    "edges": sum(len(t) for t in points_to["targets"].values()),
                    "error": points_to["error"],
                },
                "python_parameter_calls": {
                    "sites": len(parameter_values),
                    "edges": sum(len(t) for t in parameter_values.values()),
                },
                "nest_injected_calls": {
                    "sites": len(injected),
                    "edges": sum(len(t) for t in injected.values()),
                },
                "go_implementations": {
                    GO_INTERFACE_RULE.rule_id: len(implementations),
                    SCIP_GO_IMPLEMENTATION_RULE.rule_id: len(recorded.implements),
                    GO_TYPES_IMPLEMENTATION_RULE.rule_id: len(
                        set(typed.implements) - set(recorded.producers)
                    ),
                },
                "typescript_dispatches": {
                    SCIP_TYPESCRIPT_IMPLEMENTATION_RULE.rule_id: len(
                        recorded.typescript_dispatches
                    ),
                },
                "python_dispatches": {
                    SCIP_PYTHON_IMPLEMENTATION_RULE.rule_id: len(
                        recorded.python_dispatches
                    ),
                },
                "python_ast_unparsed": {
                    "python": interpreter,
                    "files": sorted(unparsed),
                },
                "python_interpreter": {
                    "version": facts["python"],
                    "declared": list(reader.declared) if reader else [],
                    "managed": bool(reader and reader.executable),
                    "errors": list(reader.errors) if reader else [],
                },
                "source_context": {
                    "declarations": len(sources),
                    "files_changed_since_analysis": changed,
                },
                "scope": "named declarations, static file imports, and "
                "name-matched calls and declared bases; no control or data-flow "
                "inference",
            },
        )
        output = StandardizedOutput(
            nodes=nodes, relationships=relationships, metadata=metadata
        )
        self._definitions = {
            n.properties["qualified_name"]: deepcopy(n.properties)
            for n in nodes
            if "Symbol" in n.labels
        }
        return output

    async def get_symbol_definitions(self):
        return deepcopy(self._definitions)

    async def cleanup(self):
        self._definitions = {}
