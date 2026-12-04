"""Python names that another module of the repository defines, folded to
the value that module gives them.

A name (``TOPIC`` after ``from app.config import TOPIC``) or a module
attribute (``config.TOPIC`` after ``from app import config``) is followed to
its definition as the scip-python index resolves the reference. When that
is a name another analyzed module binds exactly once at its top level by an
assignment, the name folds to the value of that assignment, as ``folding``
folds it in that module: literals, joins, its own constants and, under an
environment reader (``environment_reads.EnvironmentValues``), its
environment reads, resolved where the importing file runs. Anything else
(a class attribute, a function, a name bound twice, a file no index covers)
is left to the importing file's own folding.
"""

from .environment_reads import EnvironmentValues
from .folding import Folder, text
from .http import PLACEHOLDER

_MAX_DEPTH = 8


class ModuleConstants:
    def __init__(self, indexed, sources):
        """``indexed`` is the run's ``ScipReferences``; ``sources``
        {file: (tree, content)} are the analyzed Python files."""
        self.indexed = indexed
        self.sources = sources
        self.file_of = {id(content): file for file, (_, content) in sources.items()}

    def value(self, node, folder, depth):
        """The value of ``node`` in ``folder``'s file when it names another
        module's top-level constant, else None."""
        if node.type == "identifier":
            if folder.binding(node) is not None:
                return None
            target = node
        elif node.type == "attribute":
            owner = node.child_by_field_name("object")
            if owner.type == "identifier" and text(owner, folder.content) in (
                "self",
                "cls",
            ):
                return None
            target = node.child_by_field_name("attribute")
        else:
            return None
        file = self.file_of.get(id(folder.content))
        if file is None or target is None:
            return None
        sites = self.indexed.definition_sites(
            file, target.start_point.row + 1, target.start_point.column
        )
        if not sites or len(sites) != 1:
            return None
        defined, line, column = sites[0]
        if defined == file or defined not in self.sources:
            return None
        if depth >= _MAX_DEPTH:
            return PLACEHOLDER
        tree, content = self.sources[defined]
        root = tree.root_node
        name = root.descendant_for_point_range((line - 1, column), (line - 1, column))
        if name is None or name.type != "identifier":
            return None
        assignment = name.parent
        if (
            assignment is None
            or assignment.type != "assignment"
            or assignment.child_by_field_name("left") != name
            or assignment.parent is None
            or assignment.parent.type != "expression_statement"
            or assignment.parent.parent != root
        ):
            return None
        module = Folder("python", root, content)
        if folder.environment is not None:
            module.environment = EnvironmentValues(
                "python", root, content, folder.environment.resolve
            )
        bound = module.binding(name)
        if bound is None or bound[1] is None:
            return None
        return module.evaluate(bound[1], depth + 1)
