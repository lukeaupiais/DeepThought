"""The fields Go template files read and the calls that run them (gofacts
"template_read" and "template_execute" facts, toolchain.templates)."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from go_stubs import needs_go

from deepthought.analysis.adapters.languages.go import facts as go_facts
from deepthought.analysis.adapters.languages.go.toolchain import templates

MODEL = """package model

type Base struct {
\tID    int
\tTitle string
}

type Item struct {
\tBase
\tTags []Tag
}

type Tag struct{ Name string }

func (i Item) Summary() string { return i.Title }
"""

# Templates parsed once from an embedded file system with their own
# delimiters, run by name through a helper the handlers call.
VIEW = """package view

import "embed"

//go:embed *.html
var Templates embed.FS
"""

RENDER = """package web

import (
\t"html/template"
\t"io"

\t"example.test/shop/view"
)

var templates *template.Template

func Setup() error {
\tvar err error
\tglobs := []string{"*.html"}
\ttemplates, err = template.New("html").Delims("[[", "]]").ParseFS(view.Templates, globs...)
\treturn err
}

func Render(w io.Writer, name string, data any) error {
\treturn templates.ExecuteTemplate(w, name, data)
}
"""

HANDLERS = """package web

import (
\t"io"

\t"example.test/shop/model"
)

func ShowItem(w io.Writer, item model.Item) error {
\tdata := map[string]any{"Item": item}
\treturn Render(w, "item.html", data)
}
"""

ITEM = """<h1>[[.Item.Title]]</h1>
[[range .Item.Tags]]<li>[[.Name]]</li>[[end]]
<p>[[.Item.Summary]]</p>
"""

# Templates built by a helper from the file names it is given, the first
# naming the root, which calls a template another file defines.
PAGES = """package pages

import (
\t"embed"
\t"html/template"
\t"io"

\t"example.test/shop/model"
)

//go:embed tmpl/*
var files embed.FS

type server struct{ detail *template.Template }

func (s *server) newTemplate(names ...string) *template.Template {
\tpaths := make([]string, 0, len(names))
\tfor _, n := range names {
\t\tpaths = append(paths, "tmpl/"+n)
\t}
\tt := template.New(names[0])
\treturn template.Must(t.ParseFS(files, paths...))
}

func (s *server) setup() { s.detail = s.newTemplate("base.html", "detail.html") }

func (s *server) serveDetail(w io.Writer, item model.Item) {
\ts.detail.Execute(w, item)
}
"""

BASE = """<main>{{template "main" .}}</main>
"""

DETAIL = """{{define "main"}}<b>{{.ID}}</b>{{with .Tags}}{{len .}}{{end}}{{end}}
"""


def _module(root):
    files = {
        "go.mod": "module example.test/shop\n\ngo 1.22\n",
        "model/model.go": MODEL,
        "view/view.go": VIEW,
        "view/item.html": ITEM,
        "web/render.go": RENDER,
        "web/handlers.go": HANDLERS,
        "pages/pages.go": PAGES,
        "pages/tmpl/base.html": BASE,
        "pages/tmpl/detail.html": DETAIL,
    }
    for path, text in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text)
    return sorted(p for p in files if p.endswith(".go"))


@needs_go
class TemplateFactsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        root = Path(cls.directory.name)
        cls.facts = go_facts.collect(root, _module(root), [""])

    @classmethod
    def tearDownClass(cls):
        cls.directory.cleanup()

    def reads(self, file):
        return sorted(
            (line, member, declared)
            for f, line, _, _, member, declared in self.facts.template_reads
            if f == file
        )

    def test_reads_follow_the_name_and_data_through_helpers(self):
        self.assertEqual(
            self.reads("view/item.html"),
            [
                (1, "Title", ("model/model.go", 5)),
                (2, "Name", ("model/model.go", 13)),
                (2, "Tags", ("model/model.go", 10)),
                (3, "Summary", ("model/model.go", 15)),
            ],
        )

    def test_called_templates_read_with_their_own_dot(self):
        self.assertEqual(
            self.reads("pages/tmpl/detail.html"),
            [
                (1, "ID", ("model/model.go", 4)),
                (1, "Tags", ("model/model.go", 10)),
            ],
        )
        self.assertEqual(self.reads("pages/tmpl/base.html"), [])

    def test_the_call_naming_or_feeding_a_template_runs_its_files(self):
        self.assertEqual(
            sorted(self.facts.template_executions),
            [
                ("pages/pages.go", 28, 1, "pages/tmpl/base.html"),
                ("pages/pages.go", 28, 1, "pages/tmpl/detail.html"),
                ("web/handlers.go", 11, 8, "view/item.html"),
            ],
        )


class BindTests(unittest.TestCase):
    def test_reads_bind_to_one_declaration_at_the_line(self):
        facts = SimpleNamespace(
            template_reads=[
                ("a.html", 1, 2, ("m", "T"), "Name", ("m.go", 4)),
                ("a.html", 1, 2, ("m", "T"), "Name", ("m.go", 4)),
                ("a.html", 2, 0, ("m", "T"), "Label", ("m.go", 9)),
                ("a.html", 3, 0, ("m", "T"), "Gone", ("m.go", 30)),
            ]
        )
        fields = [SimpleNamespace(file="m.go", line=4, name="Name", id="f1")]
        result = SimpleNamespace(
            definitions=[
                SimpleNamespace(
                    kind="Method", file="m.go", line=9, symbol="T.Label", id="m1"
                )
            ]
        )
        reads, unbound = templates.bind(facts, fields, result)
        self.assertEqual(
            reads,
            [
                templates.TemplateRead("a.html", 1, 2, "Field", "f1"),
                templates.TemplateRead("a.html", 2, 0, "Method", "m1"),
            ],
        )
        self.assertEqual(unbound, 1)

    def test_executions_bind_to_the_innermost_function(self):
        def d(id, line, end, column=0):
            return SimpleNamespace(
                id=id,
                kind="Function",
                file="h.go",
                line=line,
                end_line=end,
                column=column,
            )

        facts = SimpleNamespace(
            template_executions=[
                ("h.go", 12, 4, "a.html"),
                ("h.go", 40, 0, "a.html"),
            ]
        )
        result = SimpleNamespace(
            definitions=[d("outer", 10, 20), d("inner", 11, 13, 5)]
        )
        runs, unbound = templates.executions(facts, result)
        self.assertEqual(runs, [templates.TemplateExecution("inner", 12, 4, "a.html")])
        self.assertEqual(unbound, 1)


if __name__ == "__main__":
    unittest.main()
