"""RedBeanNode bean types given as text, read through a SCIP index."""

import asyncio
from pathlib import Path
import re
import tempfile
import unittest

from deepthought.analysis.tools.data_contracts.tool import DataContractTool

SOURCES = {
    "server/store.js": (
        'const { R } = require("redbean-node");\n'
        "async function active() {\n"
        '    return await R.find("monitor", " active = 1 ");\n'
        "}\n"
        "async function beat() {\n"
        '    let bean = R.dispense("heartbeat");\n'
        "    await R.store(bean);\n"
        "}\n"
        "async function setting(key) {\n"
        '    return await R.findOne("setting", " `key` = ? ", [key]);\n'
        "}\n"
        "function other(cache) {\n"
        '    return cache.find("monitor");\n'
        "}\n"
        "function rows(type) {\n"
        "    return R.count(type);\n"
        "}\n"
        "function users() {\n"
        '    return rows("user");\n'
        "}\n"
    ),
}

PACKAGE = "scip-typescript npm redbean-node 0.4.0 dist/`redbean-node.d.ts`/"
APP = "scip-typescript npm app 1 server/`store.js`/"
# (line, text, symbol, definition)
OCCURRENCES = [
    (0, "R", PACKAGE + "R.", False),
    (1, "active", APP + "active().", True),
    (2, "R", PACKAGE + "R.", False),
    (2, "find", PACKAGE + "RedBeanNode#find().", False),
    (4, "beat", APP + "beat().", True),
    (5, "R", PACKAGE + "R.", False),
    (5, "dispense", PACKAGE + "RedBeanNode#dispense().", False),
    (6, "R", PACKAGE + "R.", False),
    (6, "store", PACKAGE + "RedBeanNode#store().", False),
    (8, "setting", APP + "setting().", True),
    (9, "R", PACKAGE + "R.", False),
    (9, "findOne", PACKAGE + "RedBeanNode#findOne().", False),
    (11, "other", APP + "other().", True),
    (12, "find", "scip-typescript npm cache 1 `c.d.ts`/Cache#find().", False),
    (14, "rows", APP + "rows().", True),
    (15, "R", PACKAGE + "R.", False),
    (15, "count", PACKAGE + "RedBeanNode#count().", False),
    (17, "users", APP + "users().", True),
    (18, "rows", APP + "rows().", False),
]


def index(directory):
    import deepthought
    from deepthought.analysis.tools.scip.proto import scip_pb2 as wire

    built = wire.Index()
    built.metadata.tool_info.name = "scip-typescript"
    built.metadata.tool_info.version = "0.6.2"
    lines = SOURCES["server/store.js"].split("\n")
    document = built.documents.add(relative_path="server/store.js")
    for line, text, symbol, definition in OCCURRENCES:
        match = re.search(rf"\b{text}\b", lines[line])
        document.occurrences.add(
            symbol=symbol,
            range=[line, match.start(), match.end()],
            symbol_roles=wire.Definition if definition else 0,
        )
    path = Path(directory) / ".index.scip"
    path.write_bytes(built.SerializeToString())
    return deepthought.ingest_scip(path, repository_id="r"), "sha256:test"


class BeanTypeTests(unittest.TestCase):
    def test_bean_types_name_the_tables_read_and_written(self):
        with tempfile.TemporaryDirectory() as directory:
            for name, text in SOURCES.items():
                path = Path(directory) / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            output = asyncio.run(
                DataContractTool(directory).analyze(
                    "r", languages=["javascript"], scip_indexes=(index(directory),)
                )
            )
        edges = sorted(
            (
                r.type,
                r.source_match["qualified_name"].split("::")[-2],
                r.target_match["qualified_name"].rsplit("::", 1)[1],
                r.properties["rule_id"].split(".", 1)[1],
                r.properties.get("library"),
            )
            for r in output.relationships
            if r.type in ("READS", "WRITES")
        )
        # find/findOne read the bean type's table, dispense makes a row of
        # it; store takes a bean, not a name, and another library's find
        # names nothing. A name the project's helper passes on is read where
        # it is written.
        self.assertEqual(
            edges,
            [
                ("READS", "active", "monitor", "table-name-text", "redbean-node"),
                ("READS", "setting", "setting", "table-name-text", "redbean-node"),
                ("READS", "users", "user", "table-name-text", "redbean-node"),
                ("WRITES", "beat", "heartbeat", "table-name-text", "redbean-node"),
            ],
        )


if __name__ == "__main__":
    unittest.main()
