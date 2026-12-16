"""How long one tool call may spend reading the database.

A client gives a tool call a fixed time (commonly 300 s) and drops the
whole answer when it runs out. The reads of one call (a first try, a
second try under a longer limit, the ways out of a changed check) share
one deadline under that, so a slow read ends as a timeout the call
answers around (a step refused alone, data named as unread) instead of
the client dropping the call."""

from contextlib import contextmanager
import contextvars
import time

# Seconds one call may spend, under a client's usual 300 s tool limit with
# room to write the answer.
BUDGET = 240

_DEADLINE = contextvars.ContextVar("deepthought_call_deadline", default=None)


class OutOfTime(Exception):
    """The call's time ran out before a read could start; handled as a
    database timeout."""

    code = "DeepThought.TransactionTimedOut.CallBudget"


@contextmanager
def started(budget=BUDGET):
    """Start the call's deadline, unless a call around this one did."""
    if _DEADLINE.get() is not None:
        yield
        return
    token = _DEADLINE.set(time.monotonic() + budget)
    try:
        yield
    finally:
        _DEADLINE.reset(token)


def limit(timeout):
    """``timeout``, cut to the time the call has left; ``OutOfTime`` when
    too little is left to read anything."""
    deadline = _DEADLINE.get()
    if deadline is None:
        return timeout
    left = deadline - time.monotonic()
    if left < 2:
        raise OutOfTime("the call's time ran out")
    return min(timeout, left) if timeout else left
