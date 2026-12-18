"""Where what a call is made on comes from (``syntax.argument_parameters``
with ``called_on``): the caller's own object when it calls a method on
itself, else the parameters it is built from, the same in every language."""

import unittest

from deepthought.analysis.tools.tree_sitter.syntax import argument_parameters


class CalledOnTests(unittest.TestCase):
    def test_go_method_on_its_own_receiver(self):
        text = "func (b *Block) IsValid() error {\n\treturn b.baseValidations()\n}"
        self.assertEqual(
            argument_parameters(
                "a.go", text, 1, "baseValidations", None, called_on=True
            ),
            {"S"},
        )
        # Without asking for it, only arguments are read.
        self.assertEqual(
            argument_parameters("a.go", text, 1, "baseValidations", None), set()
        )

    def test_go_value_built_from_a_parameter(self):
        text = (
            "func (a *API) handlePost(w http.ResponseWriter, r *http.Request) {\n"
            "\tvar blocks []*Block\n"
            "\tjson.NewDecoder(r.Body).Decode(&blocks)\n"
            "\tfor _, block := range blocks {\n"
            "\t\tif err := block.IsValid(); err != nil {\n"
            "\t\t\treturn\n"
            "\t\t}\n"
            "\t}\n"
            "}"
        )
        self.assertEqual(
            argument_parameters("a.go", text, 4, "IsValid", None, called_on=True), {1}
        )

    def test_python_self_and_an_object_built_from_arguments(self):
        method = (
            "    def save(self):\n        self.check()\n        db.insert(self.body)"
        )
        self.assertEqual(
            argument_parameters("a.py", method, 1, "check", None, called_on=True), {"S"}
        )
        route = "def create(body: str):\n    Note(body).save()"
        self.assertEqual(
            argument_parameters("a.py", route, 1, "save", None, called_on=True), {0}
        )

    def test_typescript_this_and_a_field_it_holds(self):
        method = (
            "  async save(): Promise<void> {\n"
            "    this.validate();\n"
            "    await this.repo.insert();\n"
            "  }"
        )
        self.assertEqual(
            argument_parameters("a.ts", method, 1, "validate", None, called_on=True),
            {"S"},
        )
        # A store the object holds was set by whatever made it: not followed.
        self.assertEqual(
            argument_parameters("a.ts", method, 2, "insert", None, called_on=True),
            set(),
        )
