"""RedBeanNode tables named as text for the data-contracts tool.

RedBeanNode names a table by a string, its "bean type": ``R.find("monitor",
"active = 1")`` reads the ``monitor`` table, ``R.dispense("heartbeat")``
makes a row of ``heartbeat`` to store. The call is identified by the symbol
the SCIP index resolves at it (a method of the ``redbean-node`` package);
the first argument is the table. A table name built at run time, and
``store``/``trash`` (given a bean, not a name), are left unread here; raw
SQL (``exec``, ``getAll``) is read as SQL text by the tool.
"""

import re

from deepthought.analysis.tools.data_contracts.name_texts import Family

# The methods whose first argument is a bean type, by what they do to it
# (lib/redbean-node.ts).
READS = frozenset(
    {"load", "find", "findStream", "findAll", "findAllStream", "findOne", "count"}
)
WRITES = frozenset({"dispense"})

_SYMBOL = re.compile(r"scip-typescript npm redbean-node \S+ .*#(\w+)\(\)\.")


def _positions(symbols):
    for symbol in symbols:
        match = _SYMBOL.fullmatch(symbol)
        if match and match.group(1) in READS | WRITES:
            return {0}
    return ()


def _method(call, content):
    function = call.child_by_field_name("function")
    if function is None or function.type != "member_expression":
        return None
    name = function.child_by_field_name("property")
    return None if name is None else content[name.start_byte : name.end_byte].decode()


def _chain(language, content, call, file=None, resolve=None):
    method = _method(call, content)
    if method in READS:
        return ("READS",)
    if method in WRITES:
        return ("WRITES",)
    return ()


FAMILY = Family("redbean-node", _positions, _chain, markers=(b"redbean-node",))
