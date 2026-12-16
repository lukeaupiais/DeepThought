"""Django models whose base class comes from an installed package."""

import asyncio
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from deepthought.analysis.adapters.frameworks.django import data_contracts as django
from deepthought.analysis.tools.data_contracts.tool import DataContractTool

PROJECT = {
    "notes/models.py": (
        "from django.db import models\n"
        "from softdel.models import SoftDeleteModel\n"
        "from other.base import Plain\n"
        "\n"
        "class Note(SoftDeleteModel):\n"
        "    text = models.TextField()\n"
        "\n"
        "class Thing(Plain):\n"
        "    pass\n"
    ),
}

# The installed releases' sources: soft-del's base reaches Django's Model
# through a relative import of another module of the package; other's
# Plain is no model.
RELEASES = {
    "soft-del==1.0": {
        "softdel/__init__.py": "",
        "softdel/models.py": (
            "from .mixins import Deletable\n"
            "class SoftDeleteModel(Deletable):\n"
            "    class Meta:\n"
            "        abstract = True\n"
        ),
        "softdel/mixins.py": (
            "from django.db import models\n"
            "class Deletable(models.Model):\n"
            "    class Meta:\n"
            "        abstract = True\n"
        ),
    },
    "other==2.0": {
        "other/__init__.py": "",
        "other/base.py": "class Plain:\n    pass\n",
    },
}

SOFT = "scip-python python soft-del 1.0 `softdel.models`/SoftDeleteModel#"
PLAIN = "scip-python python other 2.0 `other.base`/Plain#"
OWN = "scip-python python app 0 `notes.models`/"
OCCURRENCES = [
    (1, "SoftDeleteModel", SOFT, False),
    (2, "Plain", PLAIN, False),
    (4, "Note", OWN + "Note#", True),
    (4, "SoftDeleteModel", SOFT, False),
    (7, "Thing", OWN + "Thing#", True),
    (7, "Plain", PLAIN, False),
]


def write(directory, files):
    for name, text in files.items():
        path = Path(directory) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def index(directory):
    import deepthought
    from deepthought.analysis.tools.scip.proto import scip_pb2 as wire

    built = wire.Index()
    built.metadata.tool_info.name = "scip-python"
    built.metadata.tool_info.version = "0.6.8"
    lines = PROJECT["notes/models.py"].split("\n")
    document = built.documents.add(relative_path="notes/models.py")
    for line, text, symbol, definition in OCCURRENCES:
        column = lines[line].rindex(text)
        document.occurrences.add(
            symbol=symbol,
            range=[line, column, column + len(text)],
            symbol_roles=wire.Definition if definition else 0,
        )
    path = Path(directory) / ".index.scip"
    path.write_bytes(built.SerializeToString())
    return deepthought.ingest_scip(path, repository_id="r"), "sha256:test"


class LibraryModelTests(unittest.TestCase):
    def setUp(self):
        self.releases = tempfile.TemporaryDirectory()
        installed = {}
        for requirement, files in RELEASES.items():
            target = Path(self.releases.name) / requirement
            write(target, files)
            installed[requirement] = target

        def install(requirement, environ):
            if requirement not in installed:
                raise RuntimeError(f"no wheel for {requirement}")
            return installed[requirement]

        patcher = mock.patch.object(django, "_install_release", install)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.releases.cleanup)

    def test_a_base_from_an_installed_package_makes_a_model(self):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, PROJECT)
            output = asyncio.run(
                DataContractTool(directory).analyze(
                    "r", languages=["python"], scip_indexes=(index(directory),)
                )
            )
        tables = sorted(
            (
                r.source_match["qualified_name"].split("::")[-2],
                r.target_match["qualified_name"].rsplit("::", 1)[1],
            )
            for r in output.relationships
            if r.type == "MAPS_TO"
        )
        # Note's base is a model in its release's source; Thing's is not.
        self.assertEqual(tables, [("Note", "notes_note")])
        self.assertEqual(
            output.metadata.custom_metrics["django_library_bases"],
            {"bases": 2, "models": 1, "unread_releases": []},
        )

    def test_release_without_a_wheel_is_reported(self):
        found, unread = django.library_models(
            "/nonexistent",
            {("missing", "3.0", "missing.models", "Base"), (*SOFT_PARTS,)},
        )
        self.assertEqual(found, {SOFT_PARTS})
        self.assertEqual(sorted(unread), ["missing==3.0"])


SOFT_PARTS = ("soft-del", "1.0", "softdel.models", "SoftDeleteModel")


class LibraryClassTests(unittest.TestCase):
    def test_symbol_parts(self):
        self.assertEqual(django.library_class(["local 1", SOFT]), SOFT_PARTS)
        self.assertIsNone(django.library_class([OWN + "Note#method()."]))


if __name__ == "__main__":
    unittest.main()
