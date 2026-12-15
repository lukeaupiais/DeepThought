"""The declarations of one file (or one directory) among an analysis's.

Extractors that work file by file ask, for each file, for that file's
declarations out of every declaration of the analysis; filtering the whole
sequence each time costs files x declarations. ``in_file`` and
``in_directory`` group a tuple of declarations once and answer from the
groups, in the tuple's order. A tuple cannot change, so the grouping kept
for it stays right; any other sequence is filtered as asked."""

from collections import defaultdict

# The last grouped tuple (held, so its identity is not reused) and its
# groups by file and by directory, replaced as one.
_grouped = (None, {}, {})


def _groups(definitions):
    global _grouped
    grouped = _grouped
    if grouped[0] is not definitions:
        by_file, by_directory = defaultdict(list), defaultdict(list)
        for d in definitions:
            by_file[d.file].append(d)
            by_directory[d.file.rpartition("/")[0]].append(d)
        grouped = _grouped = (definitions, by_file, by_directory)
    return grouped[1], grouped[2]


def in_file(definitions, file):
    """``[d for d in definitions if d.file == file]``."""
    if not isinstance(definitions, tuple):
        return [d for d in definitions if d.file == file]
    return list(_groups(definitions)[0].get(file, ()))


def in_directory(definitions, directory):
    """``[d for d in definitions if d.file.rpartition("/")[0] == directory]``."""
    if not isinstance(definitions, tuple):
        return [d for d in definitions if d.file.rpartition("/")[0] == directory]
    return list(_groups(definitions)[1].get(directory, ()))
