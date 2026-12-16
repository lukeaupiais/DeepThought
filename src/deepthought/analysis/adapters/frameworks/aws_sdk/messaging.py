"""Amazon SQS queues and SNS topics: who sends to them and who receives.

Code sites are read from the AWS SDK's own request shapes, which every SDK
names the same way:

- Python (boto3, aioboto3): client calls ``send_message``,
  ``send_message_batch`` and ``receive_message`` with ``QueueUrl=``, and
  ``publish``/``publish_batch`` with ``TopicArn=`` (or ``TargetArn=``);
  resource objects from ``<resource("sqs")>.Queue(url)``,
  ``get_queue_by_name(QueueName=)`` or ``create_queue(QueueName=)`` and
  their ``send_message``/``send_messages``/``receive_messages``, and
  ``<resource("sns")>.Topic(arn)``/``create_topic(Name=)`` with ``publish``.
  A ``QueueUrl`` that is ``get_queue_url(QueueName=n)["QueueUrl"]`` (or
  ``create_queue``, ``create_topic(Name=n)["TopicArn"]``) names ``n``.
- JavaScript and TypeScript: AWS SDK v3 commands (``new
  SendMessageCommand({QueueUrl})``, ``SendMessageBatchCommand``,
  ``ReceiveMessageCommand`` from ``@aws-sdk/client-sqs``; ``PublishCommand``,
  ``PublishBatchCommand`` from ``@aws-sdk/client-sns``), and the method
  forms of v2 and v3 clients (``sendMessage({QueueUrl})``,
  ``publish({TopicArn})``, ...); ``Consumer.create({queueUrl})`` of
  ``sqs-consumer`` receives.
- Go (aws-sdk-go v1 and v2): ``sqs.SendMessageInput``,
  ``SendMessageBatchInput``, ``ReceiveMessageInput`` literals with
  ``QueueUrl`` and ``sns.PublishInput``/``PublishBatchInput`` with
  ``TopicArn``/``TargetArn``, as the Go type checker reads them.

A destination is the queue or topic name: the last path segment of a queue
URL, the last field of an ARN. One read from an environment variable takes
the value the deployment template sets for the functions that run the file.

Templates (CloudFormation and SAM, JSON or YAML with the short-form tags,
and the Serverless Framework's ``serverless.yml``) declare queues
(``AWS::SQS::Queue``), topics (``AWS::SNS::Topic``) and Lambda functions:
their code directory and handler, their environment and their event
sources (SAM ``Events`` of type ``SQS``/``SNS``, Serverless ``events`` of
``sqs``/``sns``, ``AWS::Lambda::EventSourceMapping``, ``AWS::SNS::
Subscription`` with protocol ``lambda``). Each event source makes the
handler function a consumer. A topic's subscription with protocol ``sqs``
delivers the topic to the queue, so each consumer of the queue consumes the
topic too.
"""

from dataclasses import dataclass, field
import json
from pathlib import Path, PurePosixPath
import re

from deepthought.common.walk import kept_directories
from deepthought.analysis.tools.tree_sitter.syntax import identifier
from deepthought.analysis.tools.service_contracts.values.folding import Folder, text
from deepthought.analysis.tools.service_contracts.routes.http import PLACEHOLDER
from deepthought.analysis.tools.service_contracts.brokers.messaging import (
    MessageEndpoint,
    MessageUnread,
    _walk,
)
from deepthought.analysis.tools.service_contracts.routes.web import (
    _js_modules,
    _python_imports,
)

# -- Names ---------------------------------------------------------------------


def queue_name(value):
    """The queue a URL (``scheme://host/account/name``) or ARN
    (``arn:partition:sqs:region:account:name``) names; None when it names
    none or the name is not fixed."""
    if value is None:
        return None
    if value.startswith("arn:"):
        parts = _arn(value)
        name = parts[5] if len(parts) == 6 and parts[2] == "sqs" else None
    else:
        match = re.fullmatch(r"(?:[a-z]+://)?[^/]+/(?:[^/]+/)+([^/?#]+)/?", value)
        name = match.group(1) if match else None
    if not name or PLACEHOLDER in name:
        return None
    return name


def topic_name(value):
    """The topic an ARN (``arn:partition:sns:region:account:name``) names."""
    if value is None or not value.startswith("arn:"):
        return None
    parts = _arn(value)
    if len(parts) != 6 or parts[2] != "sns" or not parts[5]:
        return None
    return None if PLACEHOLDER in parts[5] else parts[5]


def _arn(value):
    """The fields of an ARN; a template variable (``${aws:region}``) is one
    field's text, colons and all."""
    return re.split(r":(?![^{}]*\})", value)


_NAMES = {"sqs": queue_name, "sns": topic_name}


# -- Templates -----------------------------------------------------------------


def _yaml_loader():
    import yaml

    class Loader(yaml.SafeLoader):
        pass

    def construct(loader, suffix, node):
        if isinstance(node, yaml.ScalarNode):
            value = loader.construct_scalar(node)
        elif isinstance(node, yaml.SequenceNode):
            value = loader.construct_sequence(node, deep=True)
        else:
            value = loader.construct_mapping(node, deep=True)
        if suffix == "Ref":
            return {"Ref": value}
        if suffix == "GetAtt" and isinstance(value, str):
            value = value.split(".", 1)
        return {"Fn::" + suffix: value}

    Loader.add_multi_constructor("!", construct)
    return Loader


@dataclass
class Function:
    template: str
    name: str
    line: int
    code: str | None  # repository-relative directory, "" the root
    handler: str | None
    runtime: str | None
    entry_points: tuple = ()
    environment: dict = field(default_factory=dict)
    events: list = field(default_factory=list)  # (broker, value, line)


@dataclass
class Template:
    file: str
    queues: dict  # logical id -> queue name
    topics: dict  # logical id -> topic name
    functions: dict  # logical id -> Function
    # (topic value, endpoint value, protocol)
    subscriptions: list
    # (source value, function value, line)
    mappings: list
    unresolved: list = field(default_factory=list)
    # EventBridge rules: (event pattern, [target values], line)
    rules: list = field(default_factory=list)


_TEMPLATE_SUFFIXES = (".yaml", ".yml", ".json", ".template")
_SKIPPED = frozenset({"node_modules", ".aws-sam", ".serverless", "cdk.out"})


def template_files(root):
    """Repository-relative files that are CloudFormation, SAM or Serverless
    Framework templates, by their text."""
    root = Path(root)
    found = []
    for directory, dirs, files in _walk_directory(root):
        for name in files:
            if not name.endswith(_TEMPLATE_SUFFIXES):
                continue
            path = directory / name
            try:
                if path.stat().st_size > 4_000_000:
                    continue
                content = path.read_bytes()
            except OSError:
                continue
            if b"AWS::" in content or (
                name.startswith("serverless.") and b"functions" in content
            ):
                found.append(path.relative_to(root).as_posix())
    return sorted(found)


def _walk_directory(root):
    import os

    for directory, dirs, files in os.walk(root):
        dirs[:] = [d for d in kept_directories(directory, dirs) if d not in _SKIPPED]
        yield Path(directory), dirs, files


def _line_of(content, key):
    match = re.search(rf"^\s*[\"']?{re.escape(key)}[\"']?\s*:", content, re.M)
    return content.count("\n", 0, match.start()) + 1 if match else 1


def _self_variables(document):
    """Serverless ``${self:a.b}`` references resolved against the document.
    Other variables (``${sls:stage}``, ``${opt:region}``) keep their text:
    within one deployment each has one value, so two names written with the
    same variables are the same name."""
    pattern = re.compile(r"\$\{([^{}]*)\}")

    def look(path):
        value = document
        for part in path.split("."):
            if isinstance(value, dict) and part in value:
                value = value[part]
            else:
                return None
        return value

    def substitute(value, depth=0):
        if isinstance(value, dict):
            return {k: substitute(v, depth) for k, v in value.items()}
        if isinstance(value, list):
            return [substitute(v, depth) for v in value]
        if not isinstance(value, str) or "${" not in value or depth > 8:
            return value

        def replace(match):
            inner = match.group(1).strip()
            # ${self:custom.name, 'default'}: the first source.
            source = inner.split(",")[0].strip()
            if source.startswith("self:"):
                found = look(source[5:])
                if isinstance(found, (str, int, float)):
                    return str(substitute(str(found), depth + 1))
            return match.group(0)

        whole = pattern.fullmatch(value)
        if whole and whole.group(1).strip().startswith("self:"):
            found = look(whole.group(1).strip().split(",")[0].strip()[5:])
            if isinstance(found, dict):
                return substitute(found, depth + 1)
        previous = None
        while previous != value and "${" in value:
            previous, value = value, pattern.sub(replace, value)
        return value

    return substitute(document)


def read_template(root, file):
    """The queues, topics and functions of one template; None when the file
    is not one."""
    path = Path(root) / file
    try:
        content = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    try:
        if file.endswith(".json"):
            document = json.loads(content)
        else:
            import yaml

            document = yaml.load(content, Loader=_yaml_loader())  # noqa: S506
    except Exception:  # noqa: BLE001 - not a template this reader parses
        return None
    if not isinstance(document, dict):
        return None
    serverless = PurePosixPath(file).name.startswith("serverless.") and isinstance(
        document.get("functions"), dict
    )
    if serverless:
        document = _self_variables(document)
        resources = (document.get("resources") or {}).get("Resources") or {}
    else:
        resources = document.get("Resources")
    if not isinstance(resources, dict):
        resources = {}
    if not serverless and not any(
        isinstance(r, dict) and str(r.get("Type", "")).startswith("AWS::")
        for r in resources.values()
    ):
        return None
    directory = str(PurePosixPath(file).parent)
    directory = "" if directory == "." else directory
    template = Template(file, {}, {}, {}, [], [])
    for logical, resource in resources.items():
        if not isinstance(resource, dict):
            continue
        kind = resource.get("Type")
        properties = resource.get("Properties") or {}
        if not isinstance(properties, dict):
            properties = {}
        if kind == "AWS::SQS::Queue":
            template.queues[logical] = _fixed(_text(properties.get("QueueName"))) or (
                logical
            )
        elif kind == "AWS::SNS::Topic":
            template.topics[logical] = _fixed(_text(properties.get("TopicName"))) or (
                logical
            )
            for item in properties.get("Subscription") or ():
                if isinstance(item, dict):
                    template.subscriptions.append(
                        ({"Ref": logical}, item.get("Endpoint"), item.get("Protocol"))
                    )
        elif kind == "AWS::SNS::Subscription":
            template.subscriptions.append(
                (
                    properties.get("TopicArn"),
                    properties.get("Endpoint"),
                    properties.get("Protocol"),
                )
            )
        elif kind == "AWS::Events::Rule" and "EventPattern" in properties:
            targets = properties.get("Targets") or []
            template.rules.append(
                (
                    properties["EventPattern"],
                    [t.get("Arn") for t in targets if isinstance(t, dict)],
                    _line_of(content, logical),
                )
            )
        elif kind == "AWS::Lambda::EventSourceMapping":
            template.mappings.append(
                (
                    properties.get("EventSourceArn"),
                    properties.get("FunctionName"),
                    _line_of(content, logical),
                )
            )
    globals_ = (
        ((document.get("Globals") or {}).get("Function") or {})
        if not (serverless)
        else {}
    )
    if serverless:
        provider = document.get("provider") or {}
        for name, item in document["functions"].items():
            if not isinstance(item, dict):
                continue
            function = Function(
                file,
                name,
                _line_of(content, name),
                directory,
                _fixed(item.get("handler")),
                _fixed(item.get("runtime") or provider.get("runtime")),
                environment={
                    **_mapping(provider.get("environment")),
                    **_mapping(item.get("environment")),
                },
            )
            for event in item.get("events") or ():
                if not isinstance(event, dict):
                    continue
                for broker in ("sqs", "sns"):
                    value = event.get(broker)
                    if isinstance(value, dict):
                        if "arn" in value:
                            value = value["arn"]
                        elif broker == "sns" and "topicName" in value:
                            value = {"name": value["topicName"]}
                    elif broker == "sns" and isinstance(value, str):
                        if not value.startswith("arn:"):
                            value = {"name": value}
                    if value is not None:
                        function.events.append((broker, value, function.line))
                # eventBridge: {pattern}; the older cloudwatchEvent: {event}.
                for key, field_ in (
                    ("eventBridge", "pattern"),
                    ("cloudwatchEvent", "event"),
                ):
                    value = event.get(key)
                    if isinstance(value, dict) and field_ in value:
                        function.events.append(
                            ("eventbridge", value[field_], function.line)
                        )
            template.functions[name] = function
        # serverless-lift's queue construct: a queue and the worker function
        # it invokes with the queue's messages.
        constructs = document.get("constructs")
        for name, construct in (
            constructs if isinstance(constructs, dict) else {}
        ).items():
            if not isinstance(construct, dict) or construct.get("type") != "queue":
                continue
            logical = "construct:" + name
            template.queues[logical] = name
            worker = construct.get("worker")
            if isinstance(worker, dict):
                function = Function(
                    file,
                    logical,
                    _line_of(content, name),
                    directory,
                    _fixed(worker.get("handler")),
                    _fixed(worker.get("runtime") or provider.get("runtime")),
                    environment={
                        **_mapping(provider.get("environment")),
                        **_mapping(worker.get("environment")),
                    },
                )
                function.events.append(("sqs", {"Ref": logical}, function.line))
                template.functions[logical] = function
        return template
    for logical, resource in resources.items():
        if not isinstance(resource, dict):
            continue
        kind = resource.get("Type")
        if kind not in ("AWS::Serverless::Function", "AWS::Lambda::Function"):
            continue
        properties = resource.get("Properties") or {}
        if not isinstance(properties, dict):
            continue
        code = properties.get("CodeUri", globals_.get("CodeUri"))
        if kind == "AWS::Lambda::Function":
            code = properties.get("Code")
        code = _fixed(code) if isinstance(code, str) else None
        if code is not None and "://" in code:
            code = None
        if code is not None:
            code = str(PurePosixPath(directory, code)) if directory else code
            code = _normal(code)
        metadata = resource.get("Metadata") or {}
        entries = ()
        if isinstance(metadata, dict):
            entries = ((metadata.get("BuildProperties") or {}).get("EntryPoints")) or ()
        line = _line_of(content, logical)
        function = Function(
            file,
            logical,
            line,
            code,
            _fixed(properties.get("Handler", globals_.get("Handler"))),
            _fixed(properties.get("Runtime", globals_.get("Runtime"))),
            tuple(e for e in entries if isinstance(e, str)),
            {
                **_mapping((globals_.get("Environment") or {}).get("Variables")),
                **_mapping((properties.get("Environment") or {}).get("Variables")),
            },
        )
        events = properties.get("Events") or {}
        for event in events.values() if isinstance(events, dict) else ():
            if not isinstance(event, dict):
                continue
            event_properties = event.get("Properties") or {}
            if event.get("Type") == "SQS":
                function.events.append(("sqs", event_properties.get("Queue"), line))
            elif event.get("Type") == "SNS":
                function.events.append(("sns", event_properties.get("Topic"), line))
            elif event.get("Type") in ("EventBridgeRule", "CloudWatchEvent"):
                function.events.append(
                    ("eventbridge", event_properties.get("Pattern"), line)
                )
        template.functions[logical] = function
    return template


def _mapping(value):
    return dict(value) if isinstance(value, dict) else {}


def _normal(path):
    parts = []
    for part in PurePosixPath(path).parts:
        if part == "..":
            if not parts:
                return None
            parts.pop()
        elif part != ".":
            parts.append(part)
    return "/".join(parts)


def _fixed(value):
    """A template string with no unknown part, else None."""
    if isinstance(value, str) and PLACEHOLDER not in value and value:
        return value
    return None


def _target(template, value):
    """(kind, logical id) of a resource a template value refers to: a
    ``Ref``, a ``Fn::GetAtt`` or a ``Fn::Sub`` of only ``${X}`` or
    ``${X.Attr}``; None otherwise."""
    if not isinstance(value, dict) or len(value) != 1:
        return None
    ((key, argument),) = value.items()
    logical = None
    if key == "Ref" and isinstance(argument, str):
        logical = argument
    elif key == "Fn::GetAtt":
        if isinstance(argument, str):
            argument = argument.split(".", 1)
        if isinstance(argument, list) and argument and isinstance(argument[0], str):
            logical = argument[0]
    elif key == "Fn::Sub":
        if isinstance(argument, list) and argument:
            argument = argument[0]
        if isinstance(argument, str):
            match = re.fullmatch(r"\$\{([A-Za-z0-9]+)(?:\.[A-Za-z]+)?\}", argument)
            logical = match.group(1) if match else None
    if logical in template.queues:
        return "sqs", logical
    if logical in template.topics:
        return "sns", logical
    if logical in template.functions:
        return "function", logical
    return None


def _text(value):
    """The text of a template value with PLACEHOLDER for what is not fixed:
    a string, or a ``Fn::Sub``/``Fn::Join`` of fixed parts."""
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, dict) and len(value) == 1:
        ((key, argument),) = value.items()
        if key == "Fn::Sub":
            if isinstance(argument, list) and argument:
                argument = argument[0]
            if isinstance(argument, str):
                # ${AWS::StackName} keeps its text, as Serverless variables
                # do; ${Resource} and ${Resource.Attr} are not known here.
                return re.sub(
                    r"\$\{([^}]*)\}",
                    lambda m: m.group(0) if "::" in m.group(1) else PLACEHOLDER,
                    argument,
                )
        if key == "Fn::Join" and isinstance(argument, list) and len(argument) == 2:
            separator, parts = argument
            if isinstance(separator, str) and isinstance(parts, list):
                return separator.join(_text(p) for p in parts)
    return PLACEHOLDER


def destination(template, value, broker):
    """The name of the ``broker`` destination a template value gives."""
    target = _target(template, value)
    if target is not None:
        kind, logical = target
        if kind != broker:
            return None
        return (template.queues if kind == "sqs" else template.topics)[logical]
    if isinstance(value, dict) and set(value) == {"name"}:
        return _fixed(_text(value["name"]))
    if isinstance(value, str):
        # serverless-lift: ${construct:jobs.queueUrl} (queueArn, queueName).
        match = re.fullmatch(r"\$\{construct:([\w-]+)\.queue(?:Url|Arn|Name)\}", value)
        if match and "construct:" + match.group(1) in template.queues:
            return (
                template.queues["construct:" + match.group(1)]
                if broker == "sqs"
                else None
            )
    return _NAMES[broker](_text(value))


# -- EventBridge -------------------------------------------------------------


def pattern_names(pattern):
    """The ``source detail-type`` destinations an EventBridge event pattern
    receives, ``*`` for a field the pattern leaves open; [] when a field
    matches by content (prefix, anything-but, ...) or the pattern is not
    read."""
    if isinstance(pattern, str):
        try:
            pattern = json.loads(pattern)
        except ValueError:
            return []
    if not isinstance(pattern, dict):
        return []

    def values(*keys):
        for key in keys:
            if key in pattern:
                items = pattern[key]
                if isinstance(items, str):
                    items = [items]
                if not isinstance(items, list) or not items:
                    return None
                if not all(isinstance(i, str) and PLACEHOLDER not in i for i in items):
                    return None
                return items
        return ["*"]

    sources = values("source")
    types = values("detail-type", "detailType")
    if sources is None or types is None or (sources == ["*"] and types == ["*"]):
        return []
    return [f"{s} {t}" for s in sources for t in types]


def _matches(pattern, name):
    wanted, given = pattern.split(" ", 1), name.split(" ", 1)
    return len(given) == 2 and all(w in ("*", g) for w, g in zip(wanted, given))


# -- Handlers ------------------------------------------------------------------

_PYTHON = (".py",)
_SCRIPT = (".js", ".mjs", ".cjs", ".ts", ".mts", ".cts")


def handler_files(function, files):
    """(file, exported function name) candidates of a function's handler."""
    if function.code is None:
        return []
    runtime = function.runtime or ""
    base = function.code
    if function.handler and "." in function.handler:
        module, name = function.handler.rsplit(".", 1)
        if runtime.startswith("python") or (
            not runtime
            and any(_join(base, module.replace(".", "/") + ".py") == f for f in files)
        ):
            stem = module.replace(".", "/") if "/" not in module else module
            candidates = [_join(base, stem + s) for s in _PYTHON]
        else:
            candidates = [_join(base, module + s) for s in _SCRIPT]
            candidates += [
                _join(base, str(PurePosixPath(e).with_suffix("")) + s)
                for e in function.entry_points
                for s in _SCRIPT
            ]
        return [(c, name) for c in candidates if c in files]
    return []


_REEXPORT = re.compile(r"export\s*\{([^}]*)\}\s*from\s*['\"]([^'\"]+)['\"]")
_DEFAULT = re.compile(
    r"export\s+default\s+(?:async\s+)?(?:function\s*\*?\s*([A-Za-z_$][\w$]*)"
    r"|([A-Za-z_$][\w$]*)\s*;?\s*$)",
    re.M,
)


def _reexported(root, file, name, files, depth=0):
    """(file, name) of the declaration a module's export ``name`` re-exports
    (``export { default as name } from "./x"``), followed through relative
    modules; the default export of a module is named as declared."""
    try:
        content = (Path(root) / file).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return file, name
    if name == "default":
        match = _DEFAULT.search(content)
        if match:
            return file, match.group(1) or match.group(2)
        return file, name
    if depth > 4:
        return file, name
    for match in _REEXPORT.finditer(content):
        module = match.group(2)
        if not module.startswith("."):
            continue
        for item in match.group(1).split(","):
            original, _, local = (p.strip() for p in item.partition(" as "))
            if (local or original) != name:
                continue
            base = _normal(str(PurePosixPath(file).parent / module))
            for candidate in [base + s for s in _SCRIPT] + [
                f"{base}/index{s}" for s in _SCRIPT
            ]:
                if candidate in files:
                    return _reexported(root, candidate, original, files, depth + 1)
    return file, name


def _join(base, path):
    joined = f"{base}/{path}" if base else path
    return _normal(joined) or joined


def go_handlers(function, go_trees):
    """(file, function name) of ``lambda.Start(f)`` in the Go files of the
    function's code directory, the main package the function builds."""
    if function.code is None:
        return []
    found = []
    for file, (tree, content) in go_trees.items():
        if str(PurePosixPath(file).parent) != (function.code or "."):
            continue
        imports = _go_imports(tree.root_node, content)
        for node in _walk(tree.root_node):
            if node.type != "call_expression":
                continue
            callee = node.child_by_field_name("function")
            if callee is None or callee.type != "selector_expression":
                continue
            package = text(callee.child_by_field_name("operand"), content)
            method = text(callee.child_by_field_name("field"), content)
            if imports.get(
                package
            ) != "github.com/aws/aws-lambda-go/lambda" or not method.startswith(
                "Start"
            ):
                continue
            arguments = node.child_by_field_name("arguments").named_children
            if arguments and arguments[0].type == "identifier":
                found.append((file, text(arguments[0], content)))
            elif arguments and arguments[0].type == "call_expression":
                # lambda.Start(otel.Wrap(handler)): the wrapped function.
                inner = arguments[0].child_by_field_name("arguments")
                for item in inner.named_children if inner is not None else ():
                    if item.type == "identifier":
                        found.append((file, text(item, content)))
                        break
    return found


def _go_imports(root, content):
    imports = {}
    for node in _walk(root):
        if node.type != "import_spec":
            continue
        path = text(node.child_by_field_name("path"), content).strip('"`')
        alias = node.child_by_field_name("name")
        imports[
            text(alias, content) if alias is not None else path.rsplit("/", 1)[-1]
        ] = path
    return imports


# -- Code sites ----------------------------------------------------------------

_PY_CLIENT = {
    "send_message": ("publish", "sqs"),
    "send_message_batch": ("publish", "sqs"),
    "receive_message": ("consume", "sqs"),
    "publish": ("publish", "sns"),
    "publish_batch": ("publish", "sns"),
}
_PY_RESOURCE = {
    "send_message": "publish",
    "send_messages": "publish",
    "receive_messages": "consume",
    "publish": "publish",
}
_JS_COMMANDS = {
    "@aws-sdk/client-sqs": {
        "SendMessageCommand": ("publish", "sqs"),
        "SendMessageBatchCommand": ("publish", "sqs"),
        "ReceiveMessageCommand": ("consume", "sqs"),
    },
    "@aws-sdk/client-sns": {
        "PublishCommand": ("publish", "sns"),
        "PublishBatchCommand": ("publish", "sns"),
    },
}
_JS_METHODS = {
    "sendMessage": ("publish", "sqs"),
    "sendMessageBatch": ("publish", "sqs"),
    "receiveMessage": ("consume", "sqs"),
    "publish": ("publish", "sns"),
    "publishBatch": ("publish", "sns"),
}
_GO_PACKAGES = re.compile(
    r"github\.com/aws/aws-sdk-go(?:-v2)?/service/(sqs|sns|eventbridge)(?:/types)?"
)
_GO_INPUTS = {
    "sqs": {
        "SendMessageInput": "publish",
        "SendMessageBatchInput": "publish",
        "ReceiveMessageInput": "consume",
    },
    "sns": {"PublishInput": "publish", "PublishBatchInput": "publish"},
    "eventbridge": {"PutEventsRequestEntry": "publish"},
}
GO_IMPORTS = (
    "github.com/aws/aws-sdk-go/service/sqs",
    "github.com/aws/aws-sdk-go/service/sns",
    "github.com/aws/aws-sdk-go-v2/service/sqs",
    "github.com/aws/aws-sdk-go-v2/service/sns",
    "github.com/aws/aws-sdk-go/service/eventbridge",
    "github.com/aws/aws-sdk-go-v2/service/eventbridge",
)
# The request field that names the destination.
_FIELDS = {"sqs": ("QueueUrl",), "sns": ("TopicArn", "TargetArn")}
CODE_MARKERS = (
    b"QueueUrl",
    b"queueUrl",
    b"TopicArn",
    b"TargetArn",
    b"resource(",
    b"put_events",
    b"PutEventsCommand",
    b"putEvents",
)
_ASSIGNMENTS = {
    "assignment": ("left", "right"),
    "assignment_expression": ("left", "right"),
    "variable_declarator": ("name", "value"),
}


def _texts(folder, node, content, depth=0):
    """Every string ``node`` may hold: its one fixed value, or, for a
    variable of the function around it assigned only fixed strings (a
    default and the branches that change it), each of them; None when one
    is not fixed."""
    if node is None or depth > 6:
        return None
    if node.type in ("identifier",):
        found = folder.binding(node)
        if found is not None:
            return _texts(folder, found[1], content, depth + 1)
        name = text(node, content)
        scope = folder.scope_of(node)
        values = []
        for item in _walk(scope):
            fields = _ASSIGNMENTS.get(item.type)
            if fields is None:
                continue
            left = item.child_by_field_name(fields[0])
            if left is None or left.type != "identifier" or text(left, content) != name:
                continue
            right = item.child_by_field_name(fields[1])
            value = None if right is None else folder.evaluate(right)
            if value is None or PLACEHOLDER in value:
                return None
            values.append(value)
        return sorted(set(values)) or None
    value = folder.evaluate(node)
    return None if PLACEHOLDER in value else [value]


def _bound_name(node, content):
    """The name a literal is assigned to (``event = {...}``), or None."""
    parent = node.parent
    fields = _ASSIGNMENTS.get(parent.type) if parent is not None else None
    if fields is None or parent.child_by_field_name(fields[1]) != node:
        return None
    left = parent.child_by_field_name(fields[0])
    return (
        text(left, content) if left is not None and left.type == "identifier" else None
    )


def _member_key(node, name, folder, content):
    """The key ``name["Key"]`` or ``name.Key`` sets, or None."""
    if node is None:
        return None
    if node.type in ("subscript", "subscript_expression"):
        owner = node.child_by_field_name("value") or node.child_by_field_name("object")
        index = node.child_by_field_name("subscript") or node.child_by_field_name(
            "index"
        )
        if owner is not None and index is not None and text(owner, content) == name:
            key = folder.evaluate(index)
            return None if PLACEHOLDER in key else key
    if node.type == "member_expression":
        owner = node.child_by_field_name("object")
        if text(owner, content) == name:
            return text(node.child_by_field_name("property"), content)
    return None


def _union(lists):
    if not lists or any(items is None for items in lists):
        return None
    return sorted({item for items in lists for item in items})


def event_entries(file, tree, content, language):
    """EventBridge PutEvents entries: object or dict literals holding both
    ``Source`` and ``DetailType``, in a file that calls PutEvents."""
    root = tree.root_node
    folder = Folder(language, root, content)
    sites = []
    for node in _walk(root):
        if node.type not in ("dictionary", "object"):
            continue
        entries = {}
        for pair in node.named_children:
            if pair.type != "pair":
                continue
            key = pair.child_by_field_name("key")
            name = folder.evaluate(key) if key.type == "string" else text(key, content)
            entries[name] = pair.child_by_field_name("value")
        if "Source" not in entries and "DetailType" not in entries:
            continue
        # event = {"Source": ...}; event["DetailType"] = "...": the keys the
        # function sets on the name the literal is bound to.
        later = {"Source": [], "DetailType": []}
        bound = _bound_name(node, content)
        if bound is not None:
            for item in _walk(folder.scope_of(node)):
                fields = _ASSIGNMENTS.get(item.type)
                if fields is None or item.type == "variable_declarator":
                    continue
                left = item.child_by_field_name(fields[0])
                key = _member_key(left, bound, folder, content)
                if key in later:
                    later[key].append(item.child_by_field_name(fields[1]))
        if not all(k in entries or later[k] for k in later):
            continue
        sources = _union(
            [
                _texts(folder, v, content)
                for v in [entries.get("Source"), *later["Source"]]
                if v is not None
            ]
        )
        types = _union(
            [
                _texts(folder, v, content)
                for v in [entries.get("DetailType"), *later["DetailType"]]
                if v is not None
            ]
        )
        line, column = node.start_point.row + 1, node.start_point.column
        names = (
            None
            if sources is None or types is None
            else [f"{s} {t}" for s in sources for t in types]
        )
        sites.append(
            Site(
                file,
                line,
                column,
                "publish",
                "eventbridge",
                None if names is None else ("names", tuple(names)),
                "boto3" if language == "python" else "aws-sdk-js",
            )
        )
    return sites


@dataclass(frozen=True)
class Site:
    """A code site before its destination is known: ``value`` is
    ("text", s), ("name", s) or ("env", variable)."""

    file: str
    line: int
    column: int
    role: str
    broker: str
    value: tuple
    client: str


def _python_env(node, content, imports):
    """The variable an ``os.environ[...]``, ``os.environ.get(...)`` or
    ``os.getenv(...)`` reads, or None."""

    def origin(n):
        written = text(n, content)
        head, _, rest = written.partition(".")
        base = imports.get(head)
        if base is None:
            return None
        return base + ("." + rest if rest else "")

    folder = Folder("python", None, content)
    if node.type == "subscript":
        if origin(node.child_by_field_name("value")) in ("os.environ",):
            value = folder.evaluate(node.child_by_field_name("subscript"))
            return value if PLACEHOLDER not in value else None
    if node.type == "call":
        name = origin(node.child_by_field_name("function"))
        arguments = node.child_by_field_name("arguments")
        if name in ("os.getenv", "os.environ.get") and arguments.named_children:
            value = folder.evaluate(arguments.named_children[0])
            return value if PLACEHOLDER not in value else None
    return None


def _keyword(call, name, content):
    arguments = call.child_by_field_name("arguments")
    if arguments is None:
        return None
    for child in arguments.named_children:
        if (
            child.type == "keyword_argument"
            and text(child.child_by_field_name("name"), content) == name
        ):
            return child.child_by_field_name("value")
    return None


def python_sites(file, tree, content):
    root = tree.root_node
    imports = _python_imports(root, content)
    folder = Folder("python", root, content)
    sites = []

    def value(node, depth=0):
        if node is None or depth > 6:
            return None
        if node.type == "parenthesized_expression" and node.named_children:
            return value(node.named_children[0], depth + 1)
        env = _python_env(node, content, imports)
        if env is not None:
            return ("env", env)
        if node.type == "identifier":
            found = folder.binding(node)
            return value(found[1], depth + 1) if found else None
        if node.type == "subscript":
            # client.get_queue_url(QueueName=n)["QueueUrl"]
            key = folder.evaluate(node.child_by_field_name("subscript"))
            inner = node.child_by_field_name("value")
            if key in ("QueueUrl", "TopicArn") and inner.type == "call":
                method = _method(inner, content)
                argument = {
                    "get_queue_url": "QueueName",
                    "create_queue": "QueueName",
                    "create_topic": "Name",
                }.get(method)
                if argument is not None:
                    named = value(_keyword(inner, argument, content), depth + 1)
                    if named and named[0] == "text":
                        return ("name", named[1])
                    return named
            return None
        evaluated = folder.evaluate(node)
        return None if evaluated == PLACEHOLDER else ("text", evaluated)

    def resource_kind(node, depth=0):
        """'sqs' or 'sns' when ``node`` is a boto3 resource of that service."""
        if node is None or depth > 6:
            return None
        if node.type == "identifier":
            found = folder.binding(node)
            return resource_kind(found[1], depth + 1) if found else None
        if node.type == "call" and _method(node, content) == "resource":
            arguments = node.child_by_field_name("arguments").named_children
            if arguments:
                service = folder.evaluate(arguments[0])
                if service in ("sqs", "sns"):
                    return service
        return None

    def resource_object(node, depth=0):
        """(broker, value) of a Queue or Topic resource object."""
        if node is None or depth > 6:
            return None
        if node.type == "identifier":
            found = folder.binding(node)
            return resource_object(found[1], depth + 1) if found else None
        if node.type != "call":
            return None
        method = _method(node, content)
        callee = node.child_by_field_name("function")
        if callee.type != "attribute":
            return None
        kind = resource_kind(callee.child_by_field_name("object"))
        arguments = node.child_by_field_name("arguments").named_children
        if kind == "sqs" and method == "Queue" and arguments:
            return "sqs", value(arguments[0])
        if kind == "sqs" and method in ("get_queue_by_name", "create_queue"):
            named = value(_keyword(node, "QueueName", content))
            return "sqs", (
                ("name", named[1]) if named and named[0] == "text" else named
            )
        if kind == "sns" and method == "Topic" and arguments:
            return "sns", value(arguments[0])
        if kind == "sns" and method == "create_topic":
            named = value(_keyword(node, "Name", content))
            return "sns", (
                ("name", named[1]) if named and named[0] == "text" else named
            )
        return None

    for node in _walk(root):
        if node.type != "call":
            continue
        callee = node.child_by_field_name("function")
        if callee is None or callee.type != "attribute":
            continue
        method = text(callee.child_by_field_name("attribute"), content)
        line, column = node.start_point.row + 1, node.start_point.column
        if method in _PY_CLIENT:
            role, broker = _PY_CLIENT[method]
            argument = None
            for name in _FIELDS[broker]:
                argument = argument or _keyword(node, name, content)
            if argument is not None:
                sites.append(
                    Site(file, line, column, role, broker, value(argument), "boto3")
                )
                continue
        if method in _PY_RESOURCE:
            found = resource_object(callee.child_by_field_name("object"))
            if found is not None:
                broker, target = found
                role = _PY_RESOURCE[method]
                if broker == "sns" and role != "publish":
                    continue
                sites.append(Site(file, line, column, role, broker, target, "boto3"))
    return sites


def _method(call, content):
    callee = call.child_by_field_name("function")
    if callee is not None and callee.type == "attribute":
        return text(callee.child_by_field_name("attribute"), content)
    return None


def _object_property(node, names, content):
    """The value of the first of ``names`` a JavaScript object literal
    holds (``{QueueUrl: x}``, ``{QueueUrl}``)."""
    if node is None or node.type != "object":
        return None, None
    for child in node.named_children:
        if child.type == "pair":
            key = text(child.child_by_field_name("key"), content).strip("'\"")
            if key in names:
                return key, child.child_by_field_name("value")
        elif child.type == "shorthand_property_identifier":
            if text(child, content) in names:
                return text(child, content), child
    return None, None


def _js_env(node, content):
    """The variable ``process.env.X`` or ``process.env["X"]`` reads."""
    if node.type == "member_expression":
        owner = node.child_by_field_name("object")
        if text(owner, content) == "process.env":
            return text(node.child_by_field_name("property"), content)
    if node.type == "subscript_expression":
        owner = node.child_by_field_name("object")
        index = node.child_by_field_name("index")
        if text(owner, content) == "process.env" and index.type == "string":
            return text(index, content)[1:-1]
    return None


def script_sites(file, tree, content, language):
    root = tree.root_node
    modules = _js_modules(root, content)
    folder = Folder(language, root, content)
    sites = []

    def value(node, depth=0):
        if node is None or depth > 6:
            return None
        if (
            node.type
            in (
                "parenthesized_expression",
                "as_expression",
                "non_null_expression",
                "satisfies_expression",
            )
            and node.named_children
        ):
            return value(node.named_children[0], depth + 1)
        env = _js_env(node, content)
        if env is not None:
            return ("env", env)
        if node.type in ("identifier", "shorthand_property_identifier"):
            found = folder.binding(node)
            if found is not None:
                return value(found[1], depth + 1)
        if node.type == "binary_expression" and text(
            node.child_by_field_name("operator"), content
        ) in ("||", "??"):
            # process.env.QUEUE_URL || "default": the variable.
            left = value(node.child_by_field_name("left"), depth + 1)
            if left is not None and left[0] == "env":
                return left
        evaluated = folder.evaluate(node)
        return None if evaluated == PLACEHOLDER else ("text", evaluated)

    def add(node, role, broker, argument, client):
        if argument.type == "identifier":
            # const params = {QueueUrl: ...}; send(new SendMessageCommand(params))
            found = folder.binding(argument)
            argument = found[1] if found is not None else argument
        _, target = _object_property(argument, _FIELDS[broker], content)
        if target is None:
            return
        sites.append(
            Site(
                file,
                node.start_point.row + 1,
                node.start_point.column,
                role,
                broker,
                value(target),
                client,
            )
        )

    commands = {}
    for local, origin in modules.items():
        module, _, name = origin.rpartition(".")
        if module in _JS_COMMANDS and name in _JS_COMMANDS[module]:
            commands[local] = _JS_COMMANDS[module][name]
    for node in _walk(root):
        if node.type == "new_expression":
            constructor = node.child_by_field_name("constructor")
            found = commands.get(text(constructor, content))
            arguments = node.child_by_field_name("arguments")
            if found and arguments is not None and arguments.named_children:
                add(node, *found, arguments.named_children[0], "aws-sdk-js")
        elif node.type == "call_expression":
            callee = node.child_by_field_name("function")
            arguments = node.child_by_field_name("arguments")
            if (
                callee is None
                or callee.type != "member_expression"
                or arguments is None
                or not arguments.named_children
            ):
                continue
            method = text(callee.child_by_field_name("property"), content)
            first = arguments.named_children[0]
            if method in _JS_METHODS:
                add(node, *_JS_METHODS[method], first, "aws-sdk-js")
            elif method == "create" and modules.get(
                text(callee.child_by_field_name("object"), content), ""
            ).startswith("sqs-consumer"):
                _, target = _object_property(first, ("queueUrl",), content)
                if target is not None:
                    sites.append(
                        Site(
                            file,
                            node.start_point.row + 1,
                            node.start_point.column,
                            "consume",
                            "sqs",
                            value(target),
                            "sqs-consumer",
                        )
                    )
    return sites


def go_sites(file, literals):
    sites = []
    for literal in literals:
        package, name = literal.type
        match = _GO_PACKAGES.fullmatch(package)
        if match is None:
            continue
        broker = match.group(1)
        role = _GO_INPUTS[broker].get(name)
        if role is None:
            continue
        elements = dict(literal.elements)
        if broker == "eventbridge":
            source, kind = elements.get("Source"), elements.get("DetailType")
            if source is None or kind is None:
                continue
            found = None
            if source.text is not None and kind.text is not None:
                found = ("names", (f"{source.text} {kind.text}",))
            sites.append(
                Site(
                    file,
                    literal.line,
                    literal.column,
                    role,
                    broker,
                    found,
                    "aws-sdk-go",
                )
            )
            continue
        item = next((elements[f] for f in _FIELDS[broker] if f in elements), None)
        if item is None:
            continue
        if item.env is not None:
            found = ("env", item.env)
        elif item.text is not None:
            found = ("text", item.text)
        else:
            found = None
        sites.append(
            Site(file, literal.line, literal.column, role, broker, found, "aws-sdk-go")
        )
    return sites


# -- All of a repository -------------------------------------------------------


@dataclass
class _Placed:
    file: str
    line: int
    column: int
    declaration_id: str | None


def endpoints(root, sites, templates, files, go_trees, definitions, repository_id):
    """MessageEndpoints and MessageUnread of the code ``sites`` and the
    ``templates``' event sources."""
    files = set(files)
    found, unread = [], []
    ordinals = {}
    by_file = {}
    for d in definitions:
        by_file.setdefault(d.file, []).append(d)

    def around(file, line, column):
        point = (line, column)
        inner = [
            d
            for d in by_file.get(file, ())
            if (d.line, d.column) <= point <= (d.end_line, d.end_column)
        ]
        if not inner:
            return None
        return max(inner, key=lambda d: (d.line, d.column)).id

    def add(place, role, broker, name, client):
        key = (place.file, role, broker, name, place.line)
        ordinal = ordinals.get(key, 0)
        ordinals[key] = ordinal + 1
        found.append(
            MessageEndpoint(
                id=identifier(
                    repository_id,
                    place.file,
                    f"{role} {broker} {name} {place.line}",
                    "MessageEndpoint",
                    ordinal,
                ),
                file=place.file,
                line=place.line,
                column=place.column,
                declaration_id=place.declaration_id,
                role=role,
                broker=broker,
                destination=name,
                client=client,
            )
        )

    # Which functions run each file: those whose handler file it is, else
    # every function whose code directory holds it.
    handlers = {}
    for template in templates:
        for function in template.functions.values():
            for file, _ in handler_files(function, files):
                handlers.setdefault(file, []).append((template, function))

    def running(file):
        if file in handlers:
            return handlers[file]
        return [
            (template, function)
            for template in templates
            for function in template.functions.values()
            if function.code is not None
            and (function.code == "" or file.startswith(function.code + "/"))
        ]

    for site in sites:
        names = []
        if site.value is None:
            reason = "destination_not_literal"
        elif site.value[0] == "names":
            names = list(site.value[1])
            reason = "destination_not_literal"
        elif site.value[0] == "name":
            names = [site.value[1]] if PLACEHOLDER not in site.value[1] else []
            reason = "destination_not_literal"
        elif site.value[0] == "text":
            name = _NAMES[site.broker](site.value[1])
            names = [name] if name else []
            reason = "destination_not_literal"
        else:
            reason = "destination_from_environment"
            for template, function in running(site.file):
                if site.value[1] in function.environment:
                    name = destination(
                        template, function.environment[site.value[1]], site.broker
                    )
                    if name is not None and name not in names:
                        names.append(name)
        if not names:
            unread.append(MessageUnread(site.file, site.line, site.role, reason))
            continue
        place = _Placed(
            site.file, site.line, site.column, around(site.file, site.line, site.column)
        )
        for name in names:
            add(place, site.role, site.broker, name, site.client)

    def handler_places(function):
        places = []
        for file, name in handler_files(function, files) + go_handlers(
            function, go_trees
        ):
            match = [d for d in by_file.get(file, ()) if d.symbol == name]
            if not match and file.endswith(_SCRIPT):
                file, name = _reexported(root, file, name, files)
                match = [d for d in by_file.get(file, ()) if d.symbol == name]
            if match:
                d = min(match, key=lambda d: (d.line, d.column))
                places.append(_Placed(file, d.line, d.column, d.id))
            else:
                places.append(_Placed(file, 1, 0, None))
        return places

    for template in templates:
        sources = [
            (function, broker, value, line)
            for function in template.functions.values()
            for broker, value, line in function.events
        ]
        for source, target, line in template.mappings:
            kind = _target(template, target)
            if kind is not None and kind[0] == "function":
                sources.append((template.functions[kind[1]], "sqs", source, line))
        for topic, endpoint, protocol in template.subscriptions:
            kind = _target(template, endpoint)
            if protocol == "lambda" and kind is not None and kind[0] == "function":
                sources.append((template.functions[kind[1]], "sns", topic, 1))
        for pattern, targets, line in template.rules:
            for target in targets:
                kind = _target(template, target)
                if kind is not None and kind[0] == "function":
                    sources.append(
                        (template.functions[kind[1]], "eventbridge", pattern, line)
                    )
        for function, broker, value, line in sources:
            if broker == "eventbridge":
                names = pattern_names(value)
            else:
                name = destination(template, value, broker)
                names = [] if name is None else [name]
            if not names:
                unread.append(
                    MessageUnread(template.file, line, "consume", "source_not_literal")
                )
                continue
            places = handler_places(function)
            if not places:
                unread.append(
                    MessageUnread(template.file, line, "consume", "handler_not_found")
                )
                continue
            for place in places:
                for name in names:
                    add(place, "consume", broker, name, "aws-lambda")
    # What reaches a queue or topic from elsewhere: a topic's sqs
    # subscriptions deliver it to the queue, and an EventBridge rule's
    # matching events go to its queue and topic targets.
    delivered = {}
    for template in templates:
        for topic, endpoint, protocol in template.subscriptions:
            if protocol != "sqs":
                continue
            queue = destination(template, endpoint, "sqs")
            name = destination(template, topic, "sns")
            if queue and name:
                delivered.setdefault(("sqs", queue), set()).add(
                    ("sns", name, "sns-subscription")
                )
        for pattern, targets, _ in template.rules:
            names = pattern_names(pattern)
            for target in targets:
                kind = _target(template, target)
                if kind is None or kind[0] not in ("sqs", "sns"):
                    continue
                name = destination(template, target, kind[0])
                for event in names:
                    delivered.setdefault((kind[0], name), set()).add(
                        ("eventbridge", event, "eventbridge-target")
                    )
    seen = {(e.file, e.line, e.broker, e.destination) for e in found}
    index = 0
    while index < len(found):
        endpoint = found[index]
        index += 1
        if endpoint.role != "consume":
            continue
        for broker, name, client in sorted(
            delivered.get((endpoint.broker, endpoint.destination), ())
        ):
            key = (endpoint.file, endpoint.line, broker, name)
            if key in seen:
                continue
            seen.add(key)
            add(
                _Placed(
                    endpoint.file,
                    endpoint.line,
                    endpoint.column,
                    endpoint.declaration_id,
                ),
                "consume",
                broker,
                name,
                client,
            )
    # A pattern that leaves the source or the detail type open receives
    # each published event it matches.
    published = sorted(
        {
            e.destination
            for e in found
            if e.role == "publish" and e.broker == "eventbridge"
        }
    )
    for endpoint in list(found):
        if (
            endpoint.role != "consume"
            or endpoint.broker != "eventbridge"
            or "*" not in endpoint.destination.split(" ", 1)
        ):
            continue
        for name in published:
            if name != endpoint.destination and _matches(endpoint.destination, name):
                add(
                    _Placed(
                        endpoint.file,
                        endpoint.line,
                        endpoint.column,
                        endpoint.declaration_id,
                    ),
                    "consume",
                    "eventbridge",
                    name,
                    endpoint.client,
                )
    return found, unread
