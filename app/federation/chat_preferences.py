"""Preferences for the local copy of a federated conversation."""
import json

from app.chat_notifications import MUTE_DURATIONS
from app.chat_storage import CHAT_TIMERS, cutoff

from .identity import FederationError

PREFIX = 'federation-chat:'
DEFAULTS = {'nickname': '', 'favorite': False, 'pinned': False, 'mute_until': 0,
            'retention': 0, 'history_version': 0}


def key(uid, peer_id, actor_id):
    return f'{PREFIX}{uid}:{peer_id}:{actor_id}'


def read(db, uid, peer_id, actor_id):
    row = db.execute('SELECT value FROM app_settings WHERE key=?', (key(uid, peer_id, actor_id),)).fetchone()
    return DEFAULTS | json.loads(row[0]) if row else DEFAULTS.copy()


def for_user(db, uid):
    prefix = f'{PREFIX}{uid}:'
    return {row['key'][len(prefix):]: DEFAULTS | json.loads(row['value'])
            for row in db.execute('SELECT key,value FROM app_settings WHERE key LIKE ?', (prefix+'%',))}


def save(db, uid, peer_id, actor_id, value):
    db.execute('INSERT INTO app_settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
               (key(uid, peer_id, actor_id), json.dumps(value, ensure_ascii=False)))


def change(body, stamp):
    if not body or set(body) - {'nickname', 'favorite', 'pinned', 'mute_seconds', 'retention'}:
        raise FederationError('invalid_fields')
    result = body.copy()
    if 'nickname' in body:
        name = body['nickname']
        if not isinstance(name, str) or len(name) > 80 or any(ord(char) < 32 or ord(char) == 127 for char in name):
            raise FederationError('invalid_fields')
        result['nickname'] = name.strip()
    for field in ('favorite', 'pinned'):
        if field in body and type(body[field]) is not bool:
            raise FederationError('invalid_fields')
    if 'mute_seconds' in body:
        duration = result.pop('mute_seconds')
        if type(duration) is not int or duration not in (0, *MUTE_DURATIONS):
            raise FederationError('invalid_fields')
        result['mute_until'] = stamp + duration if duration else 0
    if 'retention' in body and (type(body['retention']) is not int or body['retention'] not in CHAT_TIMERS):
        raise FederationError('invalid_fields')
    return result


def history_cutoff(value, stamp):
    duration = value['retention']
    return max(cutoff(stamp), stamp-duration) if duration else cutoff(stamp)


def purge(db, stamp):
    rows = db.execute('SELECT key,value FROM app_settings WHERE key LIKE ?', (PREFIX+'%',)).fetchall()
    for row in rows:
        value = json.loads(row['value'])
        if value.get('retention'):
            uid, peer_id, actor_id = row['key'][len(PREFIX):].split(':')
            db.execute('DELETE FROM federation_messages WHERE owner_id=? AND peer_id=? AND actor_id=? AND created<=?',
                       (uid, peer_id, actor_id, history_cutoff(value, stamp)))
