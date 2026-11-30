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


def _worth_splitting(value):
    if isinstance(value, (list, tuple)):
        return len(value) > _SPLIT_LENGTH
    if isinstance(value, dict):
        return len(value) > _SPLIT_LENGTH or any(
            isinstance(item, (list, tuple, dict)) and len(item) > _SPLIT_LENGTH
            for item in value.values()
        )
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
            item, sort_keys=True, ensure_ascii=ensure_ascii, allow_nan=allow_nan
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
    for position, item in enumerate(value):
        if position:
            yield ", "
        yield from json_chunks(
            item, ensure_ascii=ensure_ascii, allow_nan=allow_nan, _depth=_depth + 1
        )
    yield "]"
