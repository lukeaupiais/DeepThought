"""Jinja templates read through the type checker (python.toolchain.templates)."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from deepthought.analysis.adapters.languages.python.toolchain import (
    templates as jinja,
)
from deepthought.analysis.adapters.languages.python.toolchain.pyright_calls import (
    PyrightUnavailable,
    locate_pyright,
)

MODELS = """from dataclasses import dataclass


@dataclass
class Author:
    name: str


@dataclass
class Post:
    title: str
    author: Author
    tags: list[str]

    @property
    def summary(self) -> str:
        return self.title
"""

VIEWS = """from flask import render_template

from models import Author, Post


def load() -> list[Post]:
    return [Post("t", Author("a"), [])]


def context(posts: list[Post]):
    return {"posts": posts, "count": len(posts)}


def index():
    return render_template("blog/index.html", **context(load()))


def show():
    post = load()[0]
    return render_template("blog/post.html", post=post)
"""

INDEX = """{% extends "base.html" %}
{% block body %}
{% for post in posts %}{% include "blog/_row.html" %}{% endfor %}
{% endblock %}
"""

ROW = """<li>{{ post.title }} by {{ post.author.name }}</li>
"""

POST = """{% set who = post.author %}
<h1>{{ post.summary }}</h1>{% with first = post.tags|first %}{{ first }}{% endwith %}
<p>{{ who.name }}</p>
"""


def _pinned():
    try:
        return locate_pyright()
    except PyrightUnavailable:
        return None


def _definition(id, kind, file, line, end, symbol):
    return SimpleNamespace(
        id=id, kind=kind, file=file, line=line, end_line=end, column=0, symbol=symbol
    )


class NamedTemplateTests(unittest.TestCase):
    def test_the_nearest_template_ending_with_the_name(self):
        paths = ["a/templates/x.html", "b/templates/x.html", "b/templates/sub/x.html"]
        self.assertEqual(
            jinja.named_templates("x.html", paths, "b/views.py"),
            ["b/templates/x.html"],
        )
        self.assertEqual(
            jinja.named_templates("sub/x.html", paths, "a/v.py"), [paths[2]]
        )
        self.assertEqual(jinja.named_templates("y.html", paths, "a/v.py"), [])


@unittest.skipUnless(_pinned(), "the pinned pyright is not installed")
class ReadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        root = Path(cls.directory.name)
        files = {
            "models.py": MODELS,
            "views.py": VIEWS,
            "templates/base.html": "<body>{% block body %}{% endblock %}</body>\n",
            "templates/blog/index.html": INDEX,
            "templates/blog/_row.html": ROW,
            "templates/blog/post.html": POST,
        }
        for path, text in files.items():
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_text(text)
        fields = [
            SimpleNamespace(file="models.py", line=6, name="name", id="Author.name"),
            SimpleNamespace(file="models.py", line=11, name="title", id="Post.title"),
            SimpleNamespace(file="models.py", line=12, name="author", id="Post.author"),
            SimpleNamespace(file="models.py", line=13, name="tags", id="Post.tags"),
        ]
        result = SimpleNamespace(
            coverage=[
                SimpleNamespace(file="models.py", language="python"),
                SimpleNamespace(file="views.py", language="python"),
            ],
            definitions=[
                _definition("summary", "Method", "models.py", 15, 17, "Post.summary"),
                _definition("index", "Function", "views.py", 14, 15, "index"),
                _definition("show", "Function", "views.py", 18, 20, "show"),
            ],
        )
        cls.reads, cls.runs, cls.unbound = jinja.read(root, result, fields, settings={})

    @classmethod
    def tearDownClass(cls):
        cls.directory.cleanup()

    def test_reads_follow_the_context_through_loops_includes_and_names(self):
        self.assertEqual(
            sorted((r.file, r.line, r.target) for r in self.reads),
            [
                ("templates/blog/_row.html", 1, "Author.name"),
                ("templates/blog/_row.html", 1, "Post.author"),
                ("templates/blog/_row.html", 1, "Post.title"),
                ("templates/blog/post.html", 1, "Post.author"),
                ("templates/blog/post.html", 2, "Post.tags"),
                ("templates/blog/post.html", 2, "summary"),
                ("templates/blog/post.html", 3, "Author.name"),
            ],
        )
        kinds = {r.target: r.kind for r in self.reads}
        self.assertEqual(kinds["summary"], "Method")
        self.assertEqual(kinds["Post.title"], "Field")

    def test_the_rendering_function_runs_each_template_entered(self):
        self.assertEqual(
            sorted((r.caller, r.file) for r in self.runs),
            [
                ("index", "templates/base.html"),
                ("index", "templates/blog/_row.html"),
                ("index", "templates/blog/index.html"),
                ("show", "templates/blog/post.html"),
            ],
        )


if __name__ == "__main__":
    unittest.main()
