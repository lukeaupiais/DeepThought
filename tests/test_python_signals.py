"""Django and blinker signals: sends and receivers of one signal object link
by the dotted path of the name it is bound to, as scip-python resolves the
library's Signal methods and the signal's name."""

import unittest

from deepthought.analysis.tools.service_contracts.brokers import python_signals
from test_python_jobs import READY, _Index

SOURCE = b"""from django.dispatch import receiver
from django.db.models.signals import post_save
from shop.signals import order_paid, started


@receiver(order_paid)
def on_paid(sender, **kwargs):
    pass


@receiver(post_save)
def saved(sender, **kwargs):
    pass


@started.connect
def on_started(sender):
    pass


def pay(signal):
    order_paid.send(sender=None)
    started.send("x")
    signal.send(sender=None)
"""
DJANGO = "scip-python python Django 5.1.4 `django.dispatch.dispatcher`/"
BLINKER = "scip-python python blinker 1.9.0 `blinker.base`/"
OWN = "scip-python python workspace 0 `shop.signals`/"


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
class SignalTests(unittest.TestCase):
    def test_sends_and_receivers_name_their_signal(self):
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        tree = make_parser("python", ".py").parse(SOURCE)
        references = {
            ("s.py", "receiver(order_paid)", 0, 0): DJANGO + "receiver().",
            ("s.py", "order_paid)", 0, 0): OWN + "order_paid.",
            ("s.py", "receiver(post_save)", 0, 0): DJANGO + "receiver().",
            ("s.py", "post_save)", 0, 0): "scip-python python Django 5.1.4 "
            "`django.db.models.signals`/post_save.post_save.",
            ("s.py", "started.connect", 0, 0): OWN + "started.",
            ("s.py", "connect", 0, 0): BLINKER + "Signal#connect().",
            ("s.py", "order_paid.send", 0, 0): OWN + "order_paid.",
            ("s.py", "send(sender", 0, 0): DJANGO + "Signal#send().",
            ("s.py", "started.send", 0, 0): OWN + "started.",
            ("s.py", 'send("x")', 0, 0): BLINKER + "Signal#send().",
            ("s.py", "send(sender", 1, 0): DJANGO + "Signal#send().",
        }
        index = _Index({"s.py": SOURCE}, references, {})
        found, unread = python_signals.endpoints("s.py", tree, SOURCE, index, "r", ())
        self.assertEqual(
            sorted((e.role, e.broker, e.destination, e.line) for e in found),
            [
                ("consume", "blinker", "shop.signals.started", 16),
                ("consume", "django-signal", "shop.signals.order_paid", 6),
                ("publish", "blinker", "shop.signals.started", 23),
                ("publish", "django-signal", "shop.signals.order_paid", 22),
            ],
        )
        # Django's own post_save is skipped; a signal passed in is unread.
        self.assertEqual(
            [(u.line, u.role, u.reason) for u in unread],
            [(24, "publish", "destination_not_literal")],
        )


if __name__ == "__main__":
    unittest.main()
