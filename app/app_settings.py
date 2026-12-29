"""Shared access to JSON values in app_settings."""
import json
from itertools import batched


def read_json(c, key):
    """Read an exact key in the caller's transaction, returning None if absent."""
    row = c.execute('SELECT value FROM app_settings WHERE key=?', (key,)).fetchone()
    return json.loads(row[0]) if row else None


def read_prefixed_json(c, prefix, ids):
    """Fetch exact keys for an already scoped set of IDs, omitting absent entries."""
    values = {}
    for batch in batched(dict.fromkeys(ids), 200):
        keys = tuple(prefix + identity for identity in batch)
        marks = ','.join('?' for _ in keys)
        for key, value in c.execute('SELECT key,value FROM app_settings WHERE key IN (' + marks + ')', keys):
            values[key[len(prefix):]] = json.loads(value)
    return values
