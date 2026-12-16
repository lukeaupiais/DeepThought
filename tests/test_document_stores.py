"""Document database collections Go code opens and reads or writes."""

import importlib.util
import unittest

from deepthought.analysis.tools.data_contracts.document_stores import (
    collection_uses,
    go_calls,
    python_calls,
)
from deepthought.analysis.adapters.languages.go.facts import GoCall

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_go"
)
FIRESTORE = "cloud.google.com/go/firestore"
MONGO = "go.mongodb.org/mongo-driver/v2/mongo"

SOURCE = """package store

func (d db) users() *firestore.CollectionRef {
	return d.client.Collection("users")
}

func (d db) userRef(id string) *firestore.DocumentRef {
	return d.users().Doc(id)
}

func (d db) Load(ctx context.Context, id string) error {
	_, err := d.userRef(id).Get(ctx)
	ref := d.client.Collection("teams/t1/members").Doc(id)
	return d.client.RunTransaction(ctx, func(ctx context.Context, tx *firestore.Transaction) error {
		return tx.Set(ref, nil)
	})
}

func (s store) Save(ctx context.Context, p Product) error {
	_, err := s.db.Collection(products).InsertOne(ctx, p)
	s.db.Collection(name).DeleteOne(ctx, p)
	return err
}
"""


def _position(word, occurrence=0):
    lines = SOURCE.split("\n")
    seen = 0
    for number, text in enumerate(lines, 1):
        start = 0
        while (column := text.find(word, start)) >= 0:
            before = text[column - 1] if column else " "
            if before == ".":
                if seen == occurrence:
                    return number, column
                seen += 1
            start = column + 1
    raise AssertionError(word)


def call(method, receiver, text=None, occurrence=0):
    line, column = _position(method + "(", occurrence)
    return GoCall(
        "store/db.go",
        line,
        0,
        method,
        receiver[0],
        (),
        receiver,
        ((text,),) if text is not None else (None,),
        (),
        name_line=line,
        name_column=column,
    )


def definition_sites(file, line, column):
    """users() and userRef() are declared in the file."""
    text = SOURCE.split("\n")[line - 1]
    word = text[column:].split("(")[0]
    for number, declared in enumerate(SOURCE.split("\n"), 1):
        if declared.startswith("func ") and f") {word}(" in declared:
            return ((file, number, declared.index(word)),)
    return ()


@unittest.skipUnless(READY, "tree-sitter Go is not installed")
class GoCollectionTests(unittest.TestCase):
    def test_reads_and_writes_reach_the_collection_they_start_from(self):
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        tree = make_parser("go", ".go").parse(SOURCE.encode())
        calls = [
            call("Collection", (FIRESTORE, "Client"), "users"),
            call("Collection", (FIRESTORE, "Client"), "teams/t1/members", 1),
            call("Doc", (FIRESTORE, "CollectionRef")),
            call("Get", (FIRESTORE, "DocumentRef")),
            call("Set", (FIRESTORE, "Transaction")),
            call("Collection", (MONGO, "Database"), "products", 2),
            call("InsertOne", (MONGO, "Collection")),
            # A name the code does not fix opens no known collection.
            call("Collection", (MONGO, "Database"), None, 3),
            call("DeleteOne", (MONGO, "Collection")),
        ]
        uses = collection_uses(
            go_calls(calls),
            {"store/db.go": (SOURCE.encode(), tree, "go")},
            definition_sites,
        )
        self.assertEqual(
            sorted((u.line, u.method, u.collection, u.kind, u.store) for u in uses),
            [
                # Through userRef(), which reaches users() in turn.
                (12, "Get", "users", "read", "firestore"),
                # Through a variable of the function around the closure; a
                # path names its last collection.
                (15, "Set", "members", "write", "firestore"),
                (20, "InsertOne", "products", "write", "mongodb"),
            ],
        )

    def test_a_variable_reassigned_from_itself(self):
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        # The coll on the right of coll = traced(coll) is the value before
        # that assignment, not the assignment itself.
        source = """package store

func (s store) First(ctx context.Context) error {
	coll := s.db.Collection("orders")
	coll = traced(coll)
	_, err := coll.Find(ctx, nil)
	return err
}
"""
        tree = make_parser("go", ".go").parse(source.encode())
        lines = source.split("\n")

        def at(method, receiver, text=None):
            line = next(i for i, t in enumerate(lines, 1) if f".{method}(" in t)
            return GoCall(
                "store/db.go",
                line,
                0,
                method,
                receiver[0],
                (),
                receiver,
                ((text,),) if text is not None else (None,),
                (),
                name_line=line,
                name_column=lines[line - 1].index(f".{method}(") + 1,
            )

        uses = collection_uses(
            go_calls(
                [
                    at("Collection", (MONGO, "Database"), "orders"),
                    at("Find", (MONGO, "Collection")),
                ]
            ),
            {"store/db.go": (source.encode(), tree, "go")},
            lambda file, line, column: (),
        )
        self.assertEqual(
            [(u.line, u.method, u.collection, u.kind) for u in uses],
            [(6, "Find", "orders", "read")],
        )


DATABASE = """from pymongo import MongoClient

client = MongoClient(URL)
db = client[NAME]
users = db.users
"""
ROUTES = """from shop.database import db, users

def find(id):
    return users.find_one({"_id": id})

def create(request, book):
    request.app.database["books"].insert_one(book)
    db.get_collection("orders").delete_many({})
    todos = firestore_client.collection("teams/t1/todos")
    todos.document(id).set(book)
"""
FILES = {"shop/database.py": DATABASE, "shop/routes.py": ROUTES}
PYMONGO = "scip-python python pymongo 4.9 `pymongo.synchronous.{}`/{}#{}()."
FIRESTORE_PY = "scip-python python google-cloud-firestore 2.1 `google.cloud.firestore_v1.{}`/{}#{}()."


def _word(file, line, column):
    text = FILES[file].split("\n")[line - 1]
    end = column
    while end < len(text) and (text[end].isalnum() or text[end] == "_"):
        end += 1
    return text[column:end]


class FakePythonIndex:
    METHODS = {
        "find_one": PYMONGO.format("collection", "Collection", "find_one"),
        "insert_one": PYMONGO.format("collection", "Collection", "insert_one"),
        "delete_many": PYMONGO.format("collection", "Collection", "delete_many"),
        "get_collection": PYMONGO.format("database", "Database", "get_collection"),
        "collection": FIRESTORE_PY.format("client", "Client", "collection"),
        "document": FIRESTORE_PY.format(
            "collection", "CollectionReference", "document"
        ),
        "set": FIRESTORE_PY.format("document", "DocumentReference", "set"),
    }

    def symbols(self, file, line, column):
        word = _word(file, line, column)
        return (self.METHODS[word],) if word in self.METHODS else ()

    def definition_sites(self, file, line, column):
        """``users`` and ``db`` are declared in shop/database.py."""
        word = _word(file, line, column)
        if word in ("users", "db") and file == "shop/routes.py":
            text = DATABASE.split("\n")
            number = next(i for i, t in enumerate(text, 1) if t.startswith(word + " ="))
            return (("shop/database.py", number, 0),)
        return ()


READY_PYTHON = importlib.util.find_spec("tree_sitter_python")


@unittest.skipUnless(READY and READY_PYTHON, "tree-sitter is not installed")
class PythonCollectionTests(unittest.TestCase):
    def test_python_drivers_reach_the_collection_they_start_from(self):
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        index = FakePythonIndex()
        trees, calls = {}, []
        for file, text in FILES.items():
            tree = make_parser("python", ".py").parse(text.encode())
            trees[file] = (text.encode(), tree, "python")
            calls += python_calls(file, tree, text.encode(), index.symbols)
        uses = collection_uses(calls, trees, index.definition_sites)
        self.assertEqual(
            sorted((u.line, u.method, u.collection, u.kind, u.store) for u in uses),
            [
                # users = db.users, declared in another module.
                (4, "find_one", "users", "read", "mongodb"),
                # Item access on a database.
                (7, "insert_one", "books", "write", "mongodb"),
                (8, "delete_many", "orders", "write", "mongodb"),
                (10, "set", "todos", "write", "firestore"),
            ],
        )


if __name__ == "__main__":
    unittest.main()
