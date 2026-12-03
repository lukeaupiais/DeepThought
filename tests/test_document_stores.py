"""Document database collections Go code opens and reads or writes."""

import importlib.util
import unittest

from deepthought.document_stores import go_collection_uses
from deepthought.go_facts import GoCall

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
        from deepthought.syntax import make_parser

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
        uses = go_collection_uses(
            calls, {"store/db.go": (SOURCE.encode(), tree)}, definition_sites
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


if __name__ == "__main__":
    unittest.main()
