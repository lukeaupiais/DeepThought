"""AWS CDK stacks read as deployment templates (``aws_messaging``).

A CDK app declares its queues, topics and Lambda functions as constructs
in TypeScript, JavaScript or Python. Each stack file is read like one
CloudFormation template: the constructs of the AWS Construct Library
classes below, the references between them, and the paths of the
functions' code.

- ``aws_sqs.Queue`` and ``aws_sns.Topic``: named by ``queueName``/
  ``topicName`` (``queue_name``/``topic_name``), else the construct id.
- ``aws_lambda.Function`` (code ``Code.fromAsset(path)``, ``handler``,
  ``runtime``), ``aws_lambda_nodejs.NodejsFunction`` (``entry``, ``handler``
  defaulting to ``handler``, the entry defaulting to
  ``<stack file>.<id>.ts``), ``aws-lambda-python-alpha`` ``PythonFunction``
  (``entry`` directory, ``index`` defaulting to ``index.py``, ``handler``)
  and ``aws-lambda-go-alpha`` ``GoFunction`` (``entry``): with their
  ``environment`` and ``addEnvironment(name, value)``.
- Event sources: ``SqsEventSource(queue)``/``SnsEventSource(topic)`` given
  to ``addEventSource`` or in ``events``; ``EventSourceMapping`` and
  ``addEventSourceMapping`` with ``eventSourceArn``.
- ``topic.addSubscription(SqsSubscription(queue))`` and
  ``LambdaSubscription(fn)``.

A reference is a name bound once to a construct (``const q = new
Queue(...)``, ``self.q = sqs.Queue(...)``) and its attributes
(``queue.queueUrl``, ``queue.queue_arn``, ``topic.topicArn``, ...). A path
is a string (relative to the app's directory, the nearest one holding
``cdk.json``), ``path.join``/``path.resolve`` of ``__dirname`` and strings,
or Python's ``os.path.join(os.path.dirname(__file__), ...)`` and
``Path(__file__).parent / "x"``. Constructs passed between files (a queue
one stack exports to another) are not followed.
"""

from pathlib import Path, PurePosixPath
import re

from deepthought.analysis.adapters.frameworks.aws_sdk.messaging import (
    Function,
    Template,
    _normal,
)
from deepthought.analysis.tools.service_contracts.values.folding import Folder, text
from deepthought.analysis.tools.service_contracts.routes.http import PLACEHOLDER
from deepthought.analysis.tools.service_contracts.brokers.messaging import _walk
from deepthought.analysis.tools.service_contracts.routes.web import (
    _js_modules,
    _python_imports,
)

_CLASS = re.compile(
    r"(?:aws-cdk-lib[./]|@aws-cdk[./]|aws_cdk\.)(?:aws[-_])?([a-z0-9_-]+?)"
    r"(?:-alpha)?\.([A-Z]\w*)$"
)
_FUNCTIONS = {
    ("lambda", "Function"),
    ("lambda-nodejs", "NodejsFunction"),
    ("lambda-python", "PythonFunction"),
    ("lambda-go", "GoFunction"),
}
# Attributes of a construct that stand for it in an environment value.
_ATTRIBUTES = {
    "queueUrl",
    "queueArn",
    "queueName",
    "topicArn",
    "topicName",
    "functionArn",
    "functionName",
}
CDK_MARKERS = (b"aws-cdk-lib", b"@aws-cdk/", b"aws_cdk")


def _camel(name):
    head, *rest = name.split("_")
    return head + "".join(part[:1].upper() + part[1:] for part in rest)


def _app_directory(root, file):
    """The nearest directory above ``file`` holding cdk.json, else the
    file's own directory."""
    directory = PurePosixPath(file).parent
    while True:
        candidate = "cdk.json" if str(directory) == "." else f"{directory}/cdk.json"
        if (Path(root) / candidate).is_file():
            return "" if str(directory) == "." else str(directory)
        if str(directory) in (".", ""):
            break
        directory = directory.parent
    parent = str(PurePosixPath(file).parent)
    return "" if parent == "." else parent


class _Reader:
    def __init__(self, root, file, tree, content, language, files):
        self.file = file
        self.content = content
        self.language = language
        self.root = tree.root_node
        self.python = language == "python"
        self.modules = (
            _python_imports(self.root, content)
            if self.python
            else _js_modules(self.root, content)
        )
        self.folder = Folder(language, self.root, content)
        self.files = files
        parent = str(PurePosixPath(file).parent)
        self.directory = "" if parent == "." else parent
        self.app = _app_directory(root, file)
        self.constructs = {}  # node id -> (service, class, node)
        self.rules = {}  # node id of an events.Rule -> its template rule
        self.template = Template(file, {}, {}, {}, [], [])

    # -- syntax ----------------------------------------------------------------

    def text(self, node):
        return text(node, self.content)

    def creation(self, node):
        """(callee, positional arguments, props {camelName: node}) of a
        construct creation: ``new X(scope, id, {props})`` or
        ``X(scope, id, prop=...)``."""
        if self.python:
            if node.type != "call":
                return None
            callee = node.child_by_field_name("function")
            arguments = node.child_by_field_name("arguments")
            if arguments is None or arguments.type != "argument_list":
                return None
            positional, props = [], {}
            for child in arguments.named_children:
                if child.type == "keyword_argument":
                    props[_camel(self.text(child.child_by_field_name("name")))] = (
                        child.child_by_field_name("value")
                    )
                elif child.type != "comment":
                    positional.append(child)
            return callee, positional, props
        if node.type == "new_expression":
            callee = node.child_by_field_name("constructor")
        elif node.type == "call_expression":
            callee = node.child_by_field_name("function")
        else:
            return None
        arguments = node.child_by_field_name("arguments")
        if arguments is None:
            return None
        positional = [c for c in arguments.named_children if c.type != "comment"]
        props = {}
        if positional and positional[-1].type == "object":
            props = self.object(positional[-1])
        return callee, positional, props

    def object(self, node):
        found = {}
        if node is None:
            return found
        if node.type == "object":
            for pair in node.named_children:
                if pair.type == "pair":
                    key = self.text(pair.child_by_field_name("key")).strip("'\"")
                    found[key] = pair.child_by_field_name("value")
                elif pair.type == "shorthand_property_identifier":
                    found[self.text(pair)] = pair
        elif node.type == "dictionary":
            for pair in node.named_children:
                if pair.type == "pair":
                    key = self.folder.evaluate(pair.child_by_field_name("key"))
                    if PLACEHOLDER not in key:
                        found[key] = pair.child_by_field_name("value")
        elif (
            node.type == "call"
            and self.text(node.child_by_field_name("function")) == "dict"
        ):
            for child in node.child_by_field_name("arguments").named_children:
                if child.type == "keyword_argument":
                    found[self.text(child.child_by_field_name("name"))] = (
                        child.child_by_field_name("value")
                    )
        return found

    def cdk_class(self, callee):
        """(service, class) a callee names in the AWS Construct Library."""
        written = self.text(callee)
        head, _, rest = written.partition(".")
        origin = self.modules.get(head)
        if origin is None:
            return None
        match = _CLASS.search(origin + ("." + rest if rest else ""))
        if match is None:
            return None
        return match.group(1).replace("_", "-"), match.group(2)

    def string(self, node):
        if node is None:
            return None
        value = self.folder.evaluate(node)
        return None if PLACEHOLDER in value else value

    # -- references --------------------------------------------------------------

    def construct(self, node, depth=0):
        """The construct creation an expression refers to, or None."""
        if node is None or depth > 6:
            return None
        if node.id in self.constructs:
            return self.constructs[node.id]
        if node.type in ("parenthesized_expression", "as_expression") and (
            node.named_children
        ):
            return self.construct(node.named_children[0], depth + 1)
        if node.type in ("identifier", "shorthand_property_identifier"):
            found = self.folder.binding(node)
            return self.construct(found[1], depth + 1) if found else None
        if node.type in ("member_expression", "attribute"):
            owner = node.child_by_field_name("object")
            name = self.text(
                node.child_by_field_name("attribute" if self.python else "property")
            )
            if self.text(owner) in ("this", "self"):
                return self.assigned(self.text(node), depth)
            if _camel(name) in _ATTRIBUTES:
                return self.construct(owner, depth + 1)
        return None

    def assigned(self, written, depth):
        """The one construct ``this.x``/``self.x`` is assigned in the file."""
        found = self.assignments(written)
        if len(found) != 1:
            return None
        return self.construct(found[0], depth + 1)

    def assignments(self, written):
        """The values ``this.x``/``self.x`` is assigned in the file."""
        found = []
        for node in _walk(self.root):
            if node.type in ("assignment_expression", "assignment"):
                left = node.child_by_field_name("left")
                if left is not None and self.text(left) == written:
                    found.append(node.child_by_field_name("right"))
            elif node.type == "public_field_definition":
                name = node.child_by_field_name("name")
                if name is not None and "this." + self.text(name) == written:
                    found.append(node.child_by_field_name("value"))
        return found

    def reference(self, node):
        """A template value for an expression: {"Ref": key} of a construct,
        or its string."""
        found = self.construct(node)
        if found is not None:
            return {"Ref": self.key(found[2])}
        return self.string(node)

    def key(self, node):
        return f"cdk:{node.start_point.row + 1}:{node.start_point.column}"

    # -- paths -------------------------------------------------------------------

    def path(self, node, depth=0):
        """The repository-relative path an expression gives, or None."""
        if node is None or depth > 6:
            return None
        if node.type == "identifier" and self.text(node) in ("__dirname",):
            return self.directory
        if node.type in ("identifier",):
            found = self.folder.binding(node)
            return self.path(found[1], depth + 1) if found else None
        if node.type in ("string", "template_string"):
            written = self.folder.evaluate(node)
            if node.type == "template_string" and written.startswith(PLACEHOLDER):
                # `${__dirname}/../src`
                inner = [
                    c for c in node.named_children if c.type == "template_substitution"
                ]
                if inner and self.text(inner[0].named_children[0]) == "__dirname":
                    return self.join(self.directory, written[len(PLACEHOLDER) :])
                return None
            if PLACEHOLDER in written:
                return None
            return self.join(self.app, written)
        if node.type in ("call_expression", "call"):
            callee = self.text(node.child_by_field_name("function"))
            if not self.python:
                # import { join } from "path"; import * as p from "node:path"
                head, _, rest = callee.partition(".")
                origin = self.modules.get(head, head).removeprefix("node:")
                callee = origin + ("." + rest if rest else "")
            arguments = [
                c
                for c in node.child_by_field_name("arguments").named_children
                if c.type != "comment"
            ]
            if callee in ("path.join", "path.resolve", "os.path.join") and arguments:
                base = self.path(arguments[0], depth + 1)
                if base is None:
                    return None
                for item in arguments[1:]:
                    part = self.string(item)
                    if part is None:
                        return None
                    base = self.join(base, part)
                return base
            if callee in ("os.path.dirname", "path.dirname") and arguments:
                if self.text(arguments[0]) == "__file__":
                    return self.directory
                inner = self.path(arguments[0], depth + 1)
                return None if inner is None else self.join(inner, "..")
            if callee in ("os.path.abspath", "os.path.realpath") and arguments:
                if self.text(arguments[0]) == "__file__":
                    return self.file
                return self.path(arguments[0], depth + 1)
            if callee in ("Path", "pathlib.Path") and arguments:
                if self.text(arguments[0]) == "__file__":
                    return self.file
                return self.path(arguments[0], depth + 1)
            return None
        if node.type == "attribute":
            # Path(__file__).parent, .resolve().parent
            owner = node.child_by_field_name("object")
            name = self.text(node.child_by_field_name("attribute"))
            if name == "parent":
                inner = self.path(owner, depth + 1)
                return None if inner is None else self.join(inner, "..")
            return None
        if (
            node.type == "binary_operator"
            and self.text(node.child_by_field_name("operator")) == "/"
        ):
            base = self.path(node.child_by_field_name("left"), depth + 1)
            part = self.string(node.child_by_field_name("right"))
            if base is None or part is None:
                return None
            return self.join(base, part)
        return None

    def join(self, base, part):
        if part.startswith("/"):
            return None
        joined = f"{base}/{part}" if base else part
        return _normal(joined.rstrip("/") or ".")

    # -- constructs --------------------------------------------------------------

    def read(self):
        creations = []
        for node in _walk(self.root):
            found = self.creation(node)
            if found is None:
                continue
            kind = self.cdk_class(found[0])
            if kind is None:
                continue
            self.constructs[node.id] = (*kind, node)
            creations.append((node, kind, found))
        template = self.template
        for node, (service, cls), (_, positional, props) in creations:
            key = self.key(node)
            construct_id = self.string(positional[1]) if len(positional) > 1 else None
            if (service, cls) == ("sqs", "Queue"):
                template.queues[key] = (
                    self.string(props.get("queueName")) or construct_id or key
                )
            elif (service, cls) == ("sns", "Topic"):
                template.topics[key] = (
                    self.string(props.get("topicName")) or construct_id or key
                )
        for node, (service, cls), (_, positional, props) in creations:
            if (service, cls) in _FUNCTIONS:
                construct_id = (
                    self.string(positional[1]) if len(positional) > 1 else None
                )
                function = self.function(node, cls, construct_id, props)
                if function is not None:
                    template.functions[self.key(node)] = function
        for node, (service, cls), (_, positional, props) in creations:
            if (service, cls) == ("lambda", "EventSourceMapping"):
                target = self.construct(props.get("target"))
                if target is not None:
                    template.mappings.append(
                        (
                            self.reference(props.get("eventSourceArn")),
                            {"Ref": self.key(target[2])},
                            node.start_point.row + 1,
                        )
                    )
            if (service, cls) == ("events", "Rule"):
                rule = (
                    self.literal(props.get("eventPattern")),
                    [self.event_target(t) for t in self.items(props.get("targets"))],
                    node.start_point.row + 1,
                )
                self.rules[node.id] = rule
                template.rules.append(rule)
            if (service, cls) == ("lambda", "Function") or (service, cls) in _FUNCTIONS:
                for item in self.items(props.get("events")):
                    self.event_source(self.key(node), item)
        self.calls()
        return template

    def literal(self, node):
        """An event pattern as data: objects, dicts and EventPattern(...)
        with camelCase keys, lists, and strings (PLACEHOLDER where not
        fixed)."""
        node = self.bound(node)
        if node is None:
            return None
        if node.type in ("object", "dictionary"):
            return {_camel(k): self.literal(v) for k, v in self.object(node).items()}
        if node.type in ("array", "list"):
            return [self.literal(item) for item in self.items(node)]
        created = self.creation(node)
        if created is not None and self.cdk_class(created[0]) == (
            "events",
            "EventPattern",
        ):
            return {k: self.literal(v) for k, v in created[2].items()}
        if (
            self.python
            and node.type == "call"
            and created is not None
            and not created[1]
        ):
            # EventPattern imported under another name: keyword arguments.
            return {k: self.literal(v) for k, v in created[2].items()}
        value = self.folder.evaluate(node)
        return value

    def event_target(self, node):
        """The construct an events target (``LambdaFunction(fn)``,
        ``SqsQueue(q)``, ``SnsTopic(t)``) delivers to, as a template value."""
        node = self.bound(node)
        created = self.creation(node) if node is not None else None
        if created is None or not created[1]:
            return None
        kind = self.cdk_class(created[0])
        if kind not in (
            ("events-targets", "LambdaFunction"),
            ("events-targets", "SqsQueue"),
            ("events-targets", "SnsTopic"),
        ):
            return None
        return self.reference(created[1][0])

    def items(self, node):
        if node is None or node.type not in ("array", "list"):
            return []
        return [c for c in node.named_children if c.type != "comment"]

    def function(self, node, cls, construct_id, props):
        line = node.start_point.row + 1
        handler = self.string(props.get("handler"))
        runtime = self.text(props["runtime"]) if "runtime" in props else ""
        if cls == "Function":
            code = props.get("code")
            created = self.creation(code) if code is not None else None
            directory = None
            if created is not None and self.text(created[0]).endswith(
                ("fromAsset", "from_asset")
            ):
                directory = self.path(
                    created[1][0] if created[1] else created[2].get("path")
                )
            if "PYTHON" in runtime.upper():
                runtime = "python"
            elif "NODEJS" in runtime.upper():
                runtime = "nodejs"
            elif "GO" in runtime.upper() or "PROVIDED" in runtime.upper():
                runtime = "provided"
            else:
                runtime = None
        elif cls == "NodejsFunction":
            entry = self.path(props.get("entry")) if "entry" in props else None
            if entry is None and "entry" not in props and construct_id:
                stem = PurePosixPath(self.file).with_suffix("")
                for suffix in (".ts", ".js"):
                    if f"{stem}.{construct_id}{suffix}" in self.files:
                        entry = f"{stem}.{construct_id}{suffix}"
            if entry is None:
                directory = None
            else:
                parent = str(PurePosixPath(entry).parent)
                directory = "" if parent == "." else parent
                handler = PurePosixPath(entry).stem + "." + (handler or "handler")
            runtime = "nodejs"
        elif cls == "PythonFunction":
            directory = self.path(props.get("entry"))
            index = self.string(props.get("index")) or "index.py"
            handler = (
                str(PurePosixPath(index).with_suffix("")) + "." + (handler or "handler")
            )
            runtime = "python"
        else:  # GoFunction
            entry = self.path(props.get("entry"))
            if entry is not None and entry.endswith(".go"):
                parent = str(PurePosixPath(entry).parent)
                entry = "" if parent == "." else parent
            directory = entry
            runtime = "provided"
            handler = None
        environment = {
            name: self.reference(value)
            for name, value in self.object(props.get("environment")).items()
        }
        return Function(
            self.file,
            construct_id or self.key(node),
            line,
            directory,
            handler,
            runtime,
            environment=environment,
        )

    def bound(self, node):
        """The value a name bound once holds, else the node itself."""
        if node is not None and node.type == "identifier":
            found = self.folder.binding(node)
            if found is not None:
                return found[1]
        if node is not None and node.type in ("member_expression", "attribute"):
            if self.text(node.child_by_field_name("object")) in ("this", "self"):
                values = self.assignments(self.text(node))
                if len(values) == 1:
                    return values[0]
        return node

    def event_source(self, function_key, node):
        node = self.bound(node)
        created = self.creation(node) if node is not None else None
        if created is None:
            return
        kind = self.cdk_class(created[0])
        if kind is None or not created[1]:
            return
        function = self.template.functions.get(function_key)
        if function is None:
            return
        if kind == ("lambda-event-sources", "SqsEventSource"):
            function.events.append(
                ("sqs", self.reference(created[1][0]), node.start_point.row + 1)
            )
        elif kind == ("lambda-event-sources", "SnsEventSource"):
            function.events.append(
                ("sns", self.reference(created[1][0]), node.start_point.row + 1)
            )

    def calls(self):
        """addEventSource, addEventSourceMapping, addEnvironment and
        addSubscription calls on constructs."""
        for node in _walk(self.root):
            if node.type not in ("call_expression", "call"):
                continue
            callee = node.child_by_field_name("function")
            if callee is None or callee.type not in ("member_expression", "attribute"):
                continue
            method = _camel(
                self.text(
                    callee.child_by_field_name(
                        "attribute" if self.python else "property"
                    )
                )
            )
            if method not in (
                "addEventSource",
                "addEventSourceMapping",
                "addEnvironment",
                "addSubscription",
                "addTarget",
            ):
                continue
            owner = self.construct(callee.child_by_field_name("object"))
            if owner is None:
                continue
            if method == "addTarget":
                created = self.creation(node)
                rule = self.rules.get(owner[2].id)
                if rule is not None and created and created[1]:
                    rule[1].append(self.event_target(created[1][0]))
                continue
            created = self.creation(node)
            arguments = created[1] if created else []
            key = self.key(owner[2])
            if method == "addEventSource" and arguments:
                self.event_source(key, arguments[0])
            elif method == "addEventSourceMapping":
                props = created[2]
                if key in self.template.functions:
                    self.template.mappings.append(
                        (
                            self.reference(props.get("eventSourceArn")),
                            {"Ref": key},
                            node.start_point.row + 1,
                        )
                    )
            elif method == "addEnvironment" and len(arguments) >= 2:
                name = self.string(arguments[0])
                function = self.template.functions.get(key)
                if name is not None and function is not None:
                    function.environment[name] = self.reference(arguments[1])
            elif method == "addSubscription" and arguments:
                subscription = self.creation(self.bound(arguments[0]))
                kind = self.cdk_class(subscription[0]) if subscription else None
                if kind is None or not subscription[1]:
                    continue
                target = self.reference(subscription[1][0])
                if kind == ("sns-subscriptions", "SqsSubscription"):
                    self.template.subscriptions.append(({"Ref": key}, target, "sqs"))
                elif kind == ("sns-subscriptions", "LambdaSubscription"):
                    self.template.subscriptions.append(({"Ref": key}, target, "lambda"))


def read_stack(root, file, tree, content, language, files):
    """The CDK constructs of one source file as a Template, or None when it
    declares no queue, topic or function."""
    template = _Reader(root, file, tree, content, language, set(files)).read()
    if not (template.queues or template.topics or template.functions):
        return None
    return template


def stack_sources(sources):
    """The (file, tree, content, language) sources that import the AWS
    Construct Library."""
    return [
        (c.file, tree, content, c.language)
        for c, content, tree in sources
        if c.language in ("python", "javascript", "typescript")
        and any(marker in content for marker in CDK_MARKERS)
    ]
