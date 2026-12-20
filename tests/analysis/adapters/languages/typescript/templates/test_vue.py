"""Vue component templates read through Vue's language tools
(typescript.templates.vue)."""

import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from deepthought.analysis.adapters.languages.typescript.templates import vue
from deepthought.common.tool_provisioning import ToolInstallFailed, npm_package

# The Vue release the component below is checked against.
VUE_VERSION = "3.5.32"

CONFIG = """{
  "compilerOptions": {"strict": true, "module": "ESNext",
                      "moduleResolution": "bundler", "target": "ES2020"},
  "include": ["src/**/*.ts", "src/**/*.vue"]
}
"""

MODEL = """export interface Author {
  name: string
}

export interface Post {
  title: string
  author: Author
}

export class Feed {
  posts: Post[] = []

  count(): number {
    return this.posts.length
  }
}
"""

COMPONENT = """<script setup lang="ts">
import { ref } from 'vue'
import { Feed, type Post } from './model'

defineProps<{ featured: Post }>()
const feed = new Feed()
const latest = ref<Post | null>(null)
</script>

<template>
  <p>{{ feed.count() }} posts, latest {{ latest?.title }}</p>
  <h1>{{ featured.title }}</h1>
  <article v-for="post in feed.posts" :key="post.title">
    <span>{{ post.author.name }}</span>
  </article>
</template>
"""


def _definition(id, kind, file, line, end_line, symbol):
    return SimpleNamespace(
        id=id, kind=kind, file=file, line=line, end_line=end_line, symbol=symbol
    )


class BindTests(unittest.TestCase):
    def test_reads_bind_to_the_field_or_method_declared_there(self):
        fields = [
            SimpleNamespace(file="src/model.ts", line=6, name="title", id="f1"),
            SimpleNamespace(file="src/other.ts", line=6, name="title", id="f2"),
        ]
        result = SimpleNamespace(
            definitions=[
                _definition("m1", "Method", "src/model.ts", 13, 15, "Feed.count")
            ]
        )
        found = [
            {
                "file": "src/A.vue",
                "line": 3,
                "column": 9,
                "name": "title",
                "kind": "property",
                "where": "src/model.ts",
                "at": 6,
            },
            {
                "file": "src/A.vue",
                "line": 4,
                "column": 9,
                "name": "count",
                "kind": "method",
                "where": "src/model.ts",
                "at": 13,
            },
            # No field is declared there: counted, not linked.
            {
                "file": "src/A.vue",
                "line": 5,
                "column": 9,
                "name": "meta",
                "kind": "property",
                "where": "src/model.ts",
                "at": 20,
            },
            # A component the analysis left out.
            {
                "file": "src/B.vue",
                "line": 1,
                "column": 0,
                "name": "title",
                "kind": "property",
                "where": "src/model.ts",
                "at": 6,
            },
        ]
        reads, unbound = vue.bind(found, fields, result, {"src/A.vue"})
        self.assertEqual(
            [(r.file, r.line, r.column, r.kind, r.target) for r in reads],
            [
                ("src/A.vue", 3, 9, "Field", "f1"),
                ("src/A.vue", 4, 9, "Method", "m1"),
            ],
        )
        self.assertEqual(unbound, 1)
        self.assertEqual(reads[0].rule.rule_id, "vue.template-read")


class HelperTests(unittest.TestCase):
    def setUp(self):
        try:
            vue.locate()
            self.vue = Path(npm_package("vue", VUE_VERSION)) / "node_modules"
        except (vue.VueTscUnavailable, ToolInstallFailed) as error:
            self.skipTest(str(error))

    def test_template_names_resolve_to_the_project_declarations(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "src").mkdir()
            (root / "tsconfig.json").write_text(CONFIG)
            (root / "src" / "model.ts").write_text(MODEL)
            (root / "src" / "FeedView.vue").write_text(COMPONENT)
            os.symlink(self.vue, root / "node_modules")
            found = vue.run(root)
        self.assertEqual(found["errors"], [])
        self.assertEqual(
            sorted(
                (r["line"], r["column"], r["name"], r["kind"], r["where"], r["at"])
                for r in found["reads"]
            ),
            [
                # A method of a script binding.
                (11, 13, "count", "method", "src/model.ts", 13),
                # Through a ref, unwrapped as Vue unwraps it.
                (11, 49, "title", "property", "src/model.ts", 6),
                # A prop.
                (12, 18, "title", "property", "src/model.ts", 6),
                # The v-for source and its variable.
                (13, 31, "posts", "property", "src/model.ts", 11),
                (13, 49, "title", "property", "src/model.ts", 6),
                (14, 18, "author", "property", "src/model.ts", 7),
                (14, 25, "name", "property", "src/model.ts", 2),
            ],
        )


if __name__ == "__main__":
    unittest.main()
