"""Syntax errors the tree-sitter grammar reports in source its language's own
parser accepts.

A grammar lags its language: tree-sitter-go 0.25 rejects Go 1.26's
``new(expr)``, and tree-sitter-javascript 0.25 rejects a call to a function
named ``using`` after ``await``. The file still parses around the error, but
the analysis would count it as broken source and stop the run from being
published. The language's own parser decides instead: ``gofmt -e`` (the Go
toolchain's parser) for Go, the pinned TypeScript compiler for JavaScript and
TypeScript (a Vue or Svelte component's script blocks, as the engine reads
them), and ``ruby -c`` for Ruby where a ruby is on PATH
(tree-sitter-ruby 0.23 rejects Ruby 3.1's anonymous block argument ``&``).
A file it accepts counts as analyzed, and its diagnostic becomes a
``grammar_gap`` warning for the run. A file it rejects, or a language with no
parser here, stays a syntax error.
"""

import dataclasses
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from deepthought.core.models import Diagnostic
from deepthought.common.repo_files import LINK_OUTSIDE

SYNTAX_ERROR = "syntax_error"
GRAMMAR_GAP = "grammar_gap"
_HELPER = (
    Path(__file__).parents[1]
    / "adapters/languages/typescript/native/tsmodules/parse.js"
)
_SCRIPT_LANGUAGES = {"javascript", "typescript"}


def _go_rejected(root, files, environ, timeout):
    """The files of ``files`` gofmt finds a syntax error in, or None when
    gofmt cannot be run."""
    go = shutil.which("go", path=environ.get("PATH"))
    gofmt = shutil.which("gofmt", path=environ.get("PATH"))
    if gofmt is None and go is not None:
        candidate = Path(go).resolve().with_name("gofmt")
        gofmt = str(candidate) if candidate.is_file() else None
    if gofmt is None:
        return None
    rejected = set()
    paths = [str(Path(root) / f) for f in files]
    for start in range(0, len(paths), 200):
        try:
            completed = subprocess.run(
                [gofmt, "-e", "-l", *paths[start : start + 200]],
                capture_output=True,
                text=True,
                timeout=timeout,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        for line in completed.stderr.splitlines():
            match = re.match(r"(.+?):\d+:\d+: ", line)
            if match:
                rejected.add(match.group(1))
        if completed.returncode and not completed.stderr.strip():
            return None
    return {f for f, p in zip(files, paths) if p in rejected}


def _script_rejected(root, files, environ, timeout):
    """The files of ``files`` the TypeScript compiler's parser finds a
    syntax error in, or None when it cannot be run."""
    from ..adapters.languages.typescript.modules import (
        TypeScriptUnavailable,
        locate_typescript,
    )

    try:
        node, typescript = locate_typescript(environ)
    except TypeScriptUnavailable:
        return None
    from ..tools.tree_sitter.syntax import component_reader, script_source

    # A component (Vue, Svelte) is read as its script blocks, and so is
    # what the compiler parses of it.
    sources = {}
    for file in files:
        if component_reader(file) is None:
            continue
        try:
            suffix, text = script_source(file, (Path(root) / file).read_bytes())
        except Exception:
            continue
        sources[file] = {"suffix": suffix, "text": text.decode("utf-8", "replace")}
    try:
        completed = subprocess.run(
            [node, str(_HELPER), typescript],
            input=json.dumps(
                {"root": str(Path(root).resolve()), "files": files, "sources": sources}
            ),
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode:
        return None
    parsed = {}
    for row in map(json.loads, filter(None, completed.stdout.split("\n"))):
        parsed[row["file"]] = bool(row["errors"])
    # A file the helper could not read is not known to be accepted.
    return {f for f in files if parsed.get(f, True)}


def _ruby_rejected(root, files, environ, timeout):
    """The files of ``files`` ``ruby -c`` finds a syntax error in, or None
    when no ruby is on PATH."""
    ruby = shutil.which("ruby", path=environ.get("PATH"))
    if ruby is None:
        return None
    rejected = set()
    for file in files:
        try:
            completed = subprocess.run(
                [ruby, "-c", str(Path(root) / file)],
                capture_output=True,
                text=True,
                timeout=timeout,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        if completed.returncode or "Syntax OK" not in completed.stdout:
            rejected.add(file)
    return rejected


def accepted_by_compiler(root, files_by_language, environ=None, timeout=600):
    """The files (workspace-relative, keyed by language) their language's
    own parser accepts."""
    environ = os.environ if environ is None else environ
    accepted = set()
    go = sorted(files_by_language.get("go", ()))
    if go:
        rejected = _go_rejected(root, go, environ, timeout)
        if rejected is not None:
            accepted.update(set(go) - rejected)
    scripts = sorted(
        f for language in _SCRIPT_LANGUAGES for f in files_by_language.get(language, ())
    )
    if scripts:
        rejected = _script_rejected(root, scripts, environ, timeout)
        if rejected is not None:
            accepted.update(set(scripts) - rejected)
    ruby = sorted(files_by_language.get("ruby", ()))
    if ruby:
        rejected = _ruby_rejected(root, ruby, environ, timeout)
        if rejected is not None:
            accepted.update(set(ruby) - rejected)
    return accepted


def diagnostic_text(diagnostic):
    """A diagnostic (a Diagnostic or its dict) as a warning line that names
    its file and line: ``syntax_error: a/b.go:12: Source contains ...``."""
    if not isinstance(diagnostic, dict):
        diagnostic = dataclasses.asdict(diagnostic)
    where = diagnostic.get("file")
    if where and diagnostic.get("line"):
        where = f"{where}:{diagnostic['line']}"
    message = diagnostic["message"]
    if where and not message.startswith(diagnostic["file"]):
        message = f"{where}: {message}"
    return f"{diagnostic['code']}: {message}"


def with_grammar_gaps(result, root, environ=None, timeout=600):
    """(``result`` with each file whose syntax errors its language's own
    parser rejects nothing of counted as analyzed, its ``syntax_error``
    diagnostics dropped and the status recomputed; one ``grammar_gap``
    Diagnostic per such file, for the run's warnings)."""
    if result.status != "partial":
        return result, ()
    languages = {c.file: c.language for c in result.coverage}
    errored = {}
    for diagnostic in result.diagnostics:
        if diagnostic.code == SYNTAX_ERROR and diagnostic.file in languages:
            errored.setdefault(languages[diagnostic.file], set()).add(diagnostic.file)
    if not errored:
        return result, ()
    accepted = accepted_by_compiler(root, errored, environ, timeout)
    if not accepted:
        return result, ()
    gaps = tuple(
        Diagnostic(
            GRAMMAR_GAP,
            f"{d.file}: the tree-sitter grammar cannot parse syntax the "
            "language's own parser accepts; declarations and calls inside "
            "the unparsed part are missing"
            + ("; " + d.message.split("; ", 1)[1] if "; lines " in d.message else ""),
            d.file,
            d.line,
        )
        for d in result.diagnostics
        if d.code == SYNTAX_ERROR and d.file in accepted
    )
    diagnostics = tuple(
        d
        for d in result.diagnostics
        if not (d.code == SYNTAX_ERROR and d.file in accepted)
    )
    coverage = tuple(
        dataclasses.replace(c, status="analyzed")
        if c.file in accepted and c.status == "partial"
        else c
        for c in result.coverage
    )
    status = result.status
    if not diagnostics and all(c.status == "analyzed" for c in coverage):
        status = "succeeded"
    return (
        dataclasses.replace(
            result, status=status, diagnostics=diagnostics, coverage=coverage
        ),
        gaps,
    )


GENERATED_OVERSIZE = "generated_file_skipped"


def without_generated_oversize(result, root):
    """(``result`` without the files over the size limit that the repository
    (``linguist-generated`` attributes) or linguist's rules mark generated or
    vendored (``.yarn/releases/yarn-4.13.0.cjs``),
    the status recomputed; one ``generated_file_skipped`` Diagnostic per
    file, for the run's warnings).

    Protoc's Java output runs to megabytes (one generated
    OuterClass.java can be 2.7 MB) and holds nothing a contract rule reads that its .proto does
    not; skipped, it would make every run of the repository partial."""
    from .generated_files import generated_files

    if result.status != "partial":
        return result, ()
    oversize = {d.file for d in result.diagnostics if d.code == "file_limit"}
    if not oversize:
        return result, ()
    generated = set(generated_files(root, sorted(oversize), vendored=True))
    if not generated:
        return result, ()
    skipped = tuple(
        Diagnostic(
            GENERATED_OVERSIZE,
            "generated or vendored and over max_file_bytes, so it is not read",
            d.file,
        )
        for d in result.diagnostics
        if d.code == "file_limit" and d.file in generated
    )
    diagnostics = tuple(
        d
        for d in result.diagnostics
        if not (d.code == "file_limit" and d.file in generated)
    )
    coverage = tuple(c for c in result.coverage if c.file not in generated)
    status = result.status
    if not diagnostics and all(c.status == "analyzed" for c in coverage):
        status = "succeeded"
    return (
        dataclasses.replace(
            result, status=status, diagnostics=diagnostics, coverage=coverage
        ),
        skipped,
    )


# The languages the engine is built for. A syntax error in a file of any
# other language (Ruby, Java, PHP, ...) never makes a run partial: it is
# recorded as an ``outside_focus_syntax_error`` warning on that file.
FOCUS_LANGUAGES = frozenset({"go", "javascript", "python", "typescript"})
OUTSIDE_FOCUS = "outside_focus_syntax_error"


def without_outside_focus_errors(result):
    """(``result`` with each syntax error in a file outside
    ``FOCUS_LANGUAGES`` no longer counted against it, the status recomputed;
    one ``outside_focus_syntax_error`` Diagnostic per such error)."""
    if result.status != "partial":
        return result, ()
    languages = {c.file: c.language for c in result.coverage}
    outside = {
        d.file
        for d in result.diagnostics
        if d.code == SYNTAX_ERROR
        and d.file in languages
        and languages[d.file] not in FOCUS_LANGUAGES
    }
    if not outside:
        return result, ()
    noted = tuple(
        Diagnostic(
            OUTSIDE_FOCUS,
            f"{languages[d.file]} is outside the engine's focus languages, so "
            "its syntax error does not hold the run back; declarations and "
            "calls inside the unparsed part are missing",
            d.file,
            d.line,
        )
        for d in result.diagnostics
        if d.code == SYNTAX_ERROR and d.file in outside
    )
    diagnostics = tuple(
        d
        for d in result.diagnostics
        if not (d.code == SYNTAX_ERROR and d.file in outside)
    )
    coverage = tuple(
        dataclasses.replace(c, status="analyzed")
        if c.file in outside and c.status == "partial"
        else c
        for c in result.coverage
    )
    status = result.status
    if not diagnostics and all(c.status == "analyzed" for c in coverage):
        status = "succeeded"
    return (
        dataclasses.replace(
            result, status=status, diagnostics=diagnostics, coverage=coverage
        ),
        noted,
    )


TEMPLATE_SOURCE = "template_source"
# A template engine's tags: Jinja, Django, Nunjucks and Twig statements and
# comments, Handlebars, Mustache and Go template expressions, and ERB and
# EJS tags.
_TEMPLATE_TAG = re.compile(rb"\{\{.*?\}\}|\{%.*?%\}|\{#.*?#\}|<%.*?%>")


def _template_tag_in_code(root, file, language):
    """Whether ``file`` has a template engine's tag where its language
    would have code: outside every string and comment of its parse tree."""
    from ..tools.tree_sitter.syntax import (
        LANGUAGES,
        make_parser,
        parse_source,
        script_source,
    )

    if language not in LANGUAGES:
        return False
    try:
        suffix, source = script_source(file, (Path(root) / file).read_bytes())
        tree = parse_source(make_parser(language, suffix), language, suffix, source)
    except Exception:
        return False
    tags = [m.start() for m in _TEMPLATE_TAG.finditer(source)]
    if not tags:
        return False
    literals = []
    pending = [tree.root_node]
    while pending:
        node = pending.pop()
        if "string" in node.type or "comment" in node.type:
            literals.append((node.start_byte, node.end_byte))
        else:
            pending.extend(node.children)
    return any(not any(a <= t < b for a, b in literals) for t in tags)


def without_template_sources(result, root):
    """(``result`` without the files with a syntax error that are a template
    engine's source, not the language's: a code generator's or scaffold's
    template, named for the file it renders (``client.py`` holding ``from
    {{ module_name }} import ...``). A file counts as one when a template
    tag (``{{ }}``, ``{% %}``, ``{# #}``, ``<% %>``) stands where its
    language would have code, outside any string or comment. The status is
    recomputed; one ``template_source`` Diagnostic per file, for the run's
    warnings)."""
    if result.status != "partial":
        return result, ()
    languages = {c.file: c.language for c in result.coverage}
    errored = {
        d.file
        for d in result.diagnostics
        if d.code == SYNTAX_ERROR and d.file in languages
    }
    templates = {
        file for file in errored if _template_tag_in_code(root, file, languages[file])
    }
    if not templates:
        return result, ()
    noted = tuple(
        Diagnostic(
            TEMPLATE_SOURCE,
            "a template engine's source (a template tag stands where code "
            "would), not the language's, so it is not read",
            file,
        )
        for file in sorted(templates)
    )
    diagnostics = tuple(
        d
        for d in result.diagnostics
        if not (d.code == SYNTAX_ERROR and d.file in templates)
    )
    # The file and the facts read from what parsed of it go.
    kept = {
        field: tuple(
            item for item in getattr(result, field) if item.file not in templates
        )
        for field in (
            "coverage",
            "definitions",
            "references",
            "imports",
            "call_sites",
            "supertypes",
            "packages",
            "impls",
        )
    }
    status = result.status
    if not diagnostics and all(c.status == "analyzed" for c in kept["coverage"]):
        status = "succeeded"
    return (
        dataclasses.replace(result, status=status, diagnostics=diagnostics, **kept),
        noted,
    )


def without_outside_links(result):
    """(``result`` without the links it did not read because they lead out
    of the repository, dangle or name no regular file: not the repository's
    source, so they never make a run partial. The status is recomputed; their
    Diagnostics, for the run's warnings)."""
    noted = tuple(d for d in result.diagnostics if d.code == LINK_OUTSIDE)
    if not noted:
        return result, ()
    diagnostics = tuple(d for d in result.diagnostics if d.code != LINK_OUTSIDE)
    status = result.status
    if status == "partial" and not diagnostics:
        status = (
            "succeeded"
            if all(c.status == "analyzed" for c in result.coverage)
            else status
        )
    return dataclasses.replace(result, status=status, diagnostics=diagnostics), noted


def settled(result, root):
    """``result`` with grammar gaps, oversized generated files, syntax
    errors outside the focus languages and templates no longer counted
    against it (``with_grammar_gaps``, ``without_generated_oversize``,
    ``without_outside_focus_errors``, ``without_template_sources``), links
    out of the repository (``without_outside_links``), and the Diagnostics of
    all five, for the run's warnings."""
    result, gaps = with_grammar_gaps(result, root)
    result, skipped = without_generated_oversize(result, root)
    result, outside = without_outside_focus_errors(result)
    result, templates = without_template_sources(result, root)
    result, links = without_outside_links(result)
    return result, gaps + skipped + outside + templates + links
