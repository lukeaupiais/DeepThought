"""Go code that finds a deployed unit by name to reach it.

Developer tools and tests reach a running service by looking up its pods or
Service and forwarding a port to them: gpctl's
``util.FindAnyPodForComponent(clientSet, namespace, "ws-manager-bridge")``.
Read from the syntax (tree-sitter): a call whose function name looks up
pods, Services or workloads (``Find``/``Get``/``Lookup``/``WaitFor`` ...
``Pod``/``Service``/``Deployment``/``StatefulSet``/``DaemonSet``/
``Component``) or forwards a port (``PortForward``, ``ForwardPort``), and
the string arguments it is given: literals, or constants declared once in
the repository's Go code (``k8s_metadata.key_resolver``). Which arguments
name a deployed unit is decided when the tool outputs are combined, by the
names of the repository's components (``components.bind_unit_lookups``).
"""

from dataclasses import dataclass
import re

from .k8s_metadata import _text, _walk

_LOOKUP = re.compile(
    r"^(?:Find|Get|Lookup|Select|WaitFor)\w*"
    r"(?:Pod|Pods|Service|Services|Deployment|StatefulSet|DaemonSet|Component)"
    r"\w*$",
    re.IGNORECASE,
)
_FORWARD = re.compile(r"(?:port_?forward|forward_?ports?)", re.IGNORECASE)


@dataclass(frozen=True)
class UnitLookup:
    file: str
    line: int  # 1-based
    column: int  # 0-based
    callee: str  # the called function's name
    name: str  # a string argument


def is_lookup(name):
    return bool(_LOOKUP.match(name) or _FORWARD.search(name))


def lookups(file, tree, content, resolve):
    """The UnitLookups of a Go file: one per string argument of a lookup
    call; ``resolve(node)`` gives an argument's text (None when unknown)."""
    found = []
    for node in _walk(tree.root_node):
        if node.type != "call_expression":
            continue
        function = node.child_by_field_name("function")
        arguments = node.child_by_field_name("arguments")
        if function is None or arguments is None:
            continue
        callee = _text(function, content).rsplit(".", 1)[-1]
        if not is_lookup(callee):
            continue
        for argument in arguments.named_children:
            name = resolve(argument)
            if name:
                found.append(
                    UnitLookup(
                        file,
                        node.start_point[0] + 1,
                        node.start_point[1],
                        callee,
                        name,
                    )
                )
    return found
