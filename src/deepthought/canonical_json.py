"""SHA-256 of canonical JSON without building the whole document in memory.

``json_sha256(value, **options)`` equals
``sha256(json.dumps(value, sort_keys=True, **options).encode()).hexdigest()``
for every value json.dumps accepts, and raises what json.dumps raises for the
rest. The text is produced container by container near the top of the value
and fed to the hash in bounded chunks, so a graph of millions of records is
hashed without one multi-gigabyte string. The leaves are still encoded by
``json.dumps`` itself (its C encoder), so the bytes are the same.
"""

from hashlib import sha256
import json

# Only containers this long, or holding one, are split; smaller ones are
# encoded whole by json.dumps, which is fastest. Containers this deep are
# never split: a graph's node and relationship lists are near the top.
_SPLIT_LENGTH = 256
_SPLIT_DEPTH = 4
_CHUNK = 1 << 20


class Records:
    """A list of records json.dumps would encode as their dicts, made one at
    a time as the text is produced: ``Records(items, as_dict)`` hashes as
    ``[as_dict(i) for i in items]`` without holding every dict at once."""

    __slots__ = ("items", "as_dict")

    def __init__(self, items, as_dict):
        self.items, self.as_dict = items, as_dict

    def __len__(self):
        return len(self.items)

    def __iter__(self):
        return map(self.as_dict, self.items)


def _records(value):
    """Records left inside a container encoded whole, as their list."""
    if isinstance(value, Records):
        return list(value)
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


# Values that are never split and never hold anything that is.
_SCALARS = frozenset({str, int, float, bool, type(None)})


def _worth_splitting(value):
    if isinstance(value, Records):
        return True
    if isinstance(value, (list, tuple)):
        return len(value) > _SPLIT_LENGTH
    if isinstance(value, dict):
        if len(value) > _SPLIT_LENGTH:
            return True
        # Called for every record of a large list: plain values are
        # passed over without the checks below.
        for item in value.values():
            if type(item) in _SCALARS:
                continue
            if isinstance(item, Records) or (
                isinstance(item, (list, tuple, dict)) and len(item) > _SPLIT_LENGTH
            ):
                return True
        return False
    return False


def json_sha256(value, *, ensure_ascii=True, allow_nan=True):
    """Hex SHA-256 of ``json.dumps(value, sort_keys=True, ...)``, streamed."""
    digest = sha256()
    buffer = []
    size = 0
    for piece in json_chunks(value, ensure_ascii=ensure_ascii, allow_nan=allow_nan):
        buffer.append(piece)
        size += len(piece)
        if size >= _CHUNK:
            digest.update("".join(buffer).encode())
            buffer, size = [], 0
    digest.update("".join(buffer).encode())
    return digest.hexdigest()


def json_chunks(value, *, ensure_ascii=True, allow_nan=True, _depth=0):
    """The text of ``json.dumps(value, sort_keys=True, ...)`` in pieces."""

    def dumps(item):
        return json.dumps(
            item,
            sort_keys=True,
            ensure_ascii=ensure_ascii,
            allow_nan=allow_nan,
            default=_records,
        )

    if _depth >= _SPLIT_DEPTH or not _worth_splitting(value):
        yield dumps(value)
        return
    if isinstance(value, dict):
        # json.dumps sorts keys and refuses keys it cannot sort or encode;
        # a dict of only those keys is left to it whole, so it raises the same.
        if any(type(key) is not str for key in value):
            yield dumps(value)
            return
        yield "{"
        for position, key in enumerate(sorted(value)):
            yield (", " if position else "") + dumps(key) + ": "
            yield from json_chunks(
                value[key],
                ensure_ascii=ensure_ascii,
                allow_nan=allow_nan,
                _depth=_depth + 1,
            )
        yield "}"
        return
    yield "["
    # Neighbouring items encoded whole go to json.dumps together: the text of
    # a list is its items' texts joined by ", ", so a run of them encodes as
    # one list without its brackets, in one call instead of one per item.
    run = []
    position = 0
    for item in value:
        if _depth + 1 < _SPLIT_DEPTH and _worth_splitting(item):
            if run:
                yield (", " if position else "") + dumps(run)[1:-1]
                position += len(run)
                run = []
            if position:
                yield ", "
            yield from json_chunks(
                item, ensure_ascii=ensure_ascii, allow_nan=allow_nan, _depth=_depth + 1
            )
            position += 1
        else:
            run.append(item)
            if len(run) >= _SPLIT_LENGTH:
                yield (", " if position else "") + dumps(run)[1:-1]
                position += len(run)
                run = []
    if run:
        yield (", " if position else "") + dumps(run)[1:-1]
    yield "]"
