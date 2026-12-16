"""Calls that wait on another program, started early on a thread so the
Python work after them runs meanwhile."""

import contextvars
import threading


class Background:
    """``function(*args, **kwargs)`` running on a thread of its own, in a
    copy of the caller's context; ``result()`` waits for it and returns
    what the call returned, or raises what it raised."""

    def __init__(self, function, *args, **kwargs):
        self._value = self._error = None
        context = contextvars.copy_context()
        self._thread = threading.Thread(
            target=context.run,
            args=(self._run, function, args, kwargs),
            name=getattr(function, "__name__", "background"),
            daemon=True,
        )
        self._thread.start()

    def _run(self, function, args, kwargs):
        try:
            self._value = function(*args, **kwargs)
        except BaseException as error:  # handed to result()
            self._error = error

    def result(self):
        self._thread.join()
        if self._error is not None:
            error, self._error = self._error, None
            raise error
        return self._value
