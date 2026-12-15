"""Retire the single-reminder offers from Space 5.7 without touching accepted copies."""
import json

PREFIX = 'federation-reminder:'
TERMINAL = frozenset({'accepted', 'declined', 'cancelled'})

def rows(db, pattern):
    return [(row['key'], json.loads(row['value']))
            for row in db.execute('SELECT key,value FROM app_settings WHERE key LIKE ?', (pattern,)).fetchall()]


def purge(db, stamp):
    for name, value in rows(db, PREFIX+'%'):
        if value['expires'] <= stamp:
            db.execute('DELETE FROM app_settings WHERE key=?', (name,))


def clear_pending(db):
    # Keep terminal receipts so that a restored copy cannot be accepted again
    # even if the user deleted that copy before taking the backup.
    for name, value in rows(db, PREFIX+'%'):
        if ':out:' in name or value['status'] not in TERMINAL:
            db.execute('DELETE FROM app_settings WHERE key=?', (name,))
