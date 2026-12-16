"""Stage 1: read facts from source. Language-free: language and framework
specifics come from the readers plugins contribute."""

from ..contributions import readers


def extract(sources):
    """The facts every contributed reader finds in ``sources``."""
    facts = []
    for languages, read in readers():
        facts.extend(read([s for s in sources if s.language in languages]))
    return facts
