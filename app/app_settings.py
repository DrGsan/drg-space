"""Shared access to JSON values in app_settings."""
import json


def read_json(c, key):
    """Read an exact key in the caller's transaction, returning None if absent."""
    row = c.execute('SELECT value FROM app_settings WHERE key=?', (key,)).fetchone()
    return json.loads(row[0]) if row else None
