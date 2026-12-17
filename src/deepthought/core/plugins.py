"""The plugin interface: what a language or framework plugin declares, and the
registry through which its contributions reach the tools.

A plugin is a package under ``deepthought.analysis.adapters`` whose
``plugin.py`` defines ``PLUGIN``. Loading it calls ``PLUGIN.register`` with
the registry, which records each contribution under a named point
(``"<tool>.<what>"``, such as ``"service_contracts.route_readers"``). A tool
reads its points with ``contributions``; it never imports a plugin. The
analysis package sets ``discover``, so plugins load on the first read. Core
names no language, framework or tool.
"""

from dataclasses import dataclass, field
from typing import Callable

KINDS = frozenset({"language", "framework"})


@dataclass(frozen=True)
class Plugin:
    """``name``: the plugin's package name. ``kind``: ``language`` or
    ``framework``. ``languages``: the languages it reads (a language plugin
    names itself). ``documentation``: where the behaviour it encodes is
    documented. ``register``: called once with the ``ContributionRegistry``."""

    name: str
    kind: str
    languages: tuple[str, ...]
    documentation: tuple[str, ...] = ()
    register: Callable[["ContributionRegistry"], None] | None = None

    def __post_init__(self):
        if self.kind not in KINDS:
            raise ValueError(f"Plugin kind must be one of {sorted(KINDS)}")
        if not self.languages:
            raise ValueError("A plugin names the languages it reads")


@dataclass(frozen=True)
class Contribution:
    plugin: str
    value: object


@dataclass
class ContributionRegistry:
    """Contributions by point, in the order plugins registered them."""

    plugins: dict[str, Plugin] = field(default_factory=dict)
    discover: Callable[[], None] | None = None
    _points: dict[str, list[Contribution]] = field(default_factory=dict)
    _current: str | None = None
    _discovered: bool = False

    def load(self, plugin: Plugin):
        """Record ``plugin`` and let it register its contributions."""
        if plugin.name in self.plugins:
            return
        self.plugins[plugin.name] = plugin
        if plugin.register is not None:
            self._current = plugin.name
            try:
                plugin.register(self)
            finally:
                self._current = None

    def contribute(self, point: str, value):
        """Add ``value`` at ``point`` for the plugin being loaded."""
        if self._current is None:
            raise RuntimeError("Contributions are made while a plugin loads")
        if "." not in point:
            raise ValueError("A point is named '<tool>.<what>'")
        self._points.setdefault(point, []).append(Contribution(self._current, value))

    def contributions(self, point: str) -> tuple[Contribution, ...]:
        """What plugins contributed at ``point``. The first read runs
        ``discover`` (set by whoever knows where plugins live), so a tool
        used on its own still sees every plugin."""
        self.discover_once()
        return tuple(self._points.get(point, ()))

    def discover_once(self):
        """Run ``discover`` unless it ran already: every plugin is loaded,
        with what it registers."""
        if not self._discovered and self.discover is not None:
            self._discovered = True
            self.discover()


plugin_registry = ContributionRegistry()
