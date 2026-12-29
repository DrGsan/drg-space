"""Non-authorizing local-copy registrations and short-lived operation receipts.

The existing encrypted settings store provides unique keys in the same
transaction as the note. The portable backup deliberately excludes this
namespace. Restoring even onto the same installation rotates the generation.
"""
import hashlib
import json
import secrets

from app.app_settings import read_json
from app.http import HTTPError
from app.i18n import message

DAY = 86400
LIFETIME = 30 * DAY
GRACE = 7 * DAY
PREFIX = 'offline-note:'
GENERATION = PREFIX + 'generation'
RECEIPTS = PREFIX + 'receipt:'


def purge(c, stamp):
    # Expiry leads each receipt and reverse-index key. Avoid decrypting all
    # receipts (or unrelated site settings) during scheduled maintenance.
    c.execute('DELETE FROM app_settings WHERE key>=? AND key<?',
              (RECEIPTS, RECEIPTS + f'{stamp+1:012d}:'))


def clear_owner(c, uid):
    c.execute('DELETE FROM app_settings WHERE key LIKE ? OR key LIKE ?',
              (PREFIX + 'device:' + uid + ':%', RECEIPTS + '%:' + uid + ':%'))


def _insert(c, key, value):
    c.execute('INSERT INTO app_settings(key,value) VALUES(?,?)',
              (key, json.dumps(value, separators=(',', ':'))))


def identity(c, uid, stamp, *, initialize=True):
    installation = c.backend.storage_id
    if not installation:
        raise HTTPError(503, message('invalidSession'))
    generation = read_json(c, GENERATION)
    if generation is None:
        if not initialize:
            raise HTTPError(403, message('invalidSession'))
        generation = secrets.token_hex(16)
        _insert(c, GENERATION, generation)
    return dict(account_id=uid, installation=installation, generation=generation,
                server_time=stamp, valid_until=stamp + DAY)


def _key(uid, family):
    return PREFIX + 'device:' + uid + ':' + family


def _issue(family, stamp):
    return {'device_id': family + secrets.token_hex(16), 'expires_at': stamp + LIFETIME}


def register(c, uid, stamp):
    info = identity(c, uid, stamp)
    family = secrets.token_hex(16)
    device = _issue(family, stamp)
    _insert(c, _key(uid, family), {'current': device})
    return info | device


def authorize(c, uid, stamp, device, action):
    """Derive identity from the authenticated account, never the request.

    A family has one active operation namespace. Renewal replaces it instead
    of extending a window in which forgotten operations could be replayed.
    The preceding namespace is readable for receipt recovery only.
    """
    info = identity(c, uid, stamp, initialize=False)
    if any(getattr(device, field) != info[field] for field in ('account_id', 'installation', 'generation')):
        raise HTTPError(403, message('invalidSession'))
    family = device.device_id[:32]
    key = _key(uid, family)
    record = read_json(c, key)
    if not record:
        raise HTTPError(403, message('invalidSession'))
    current, previous = record['current'], record.get('previous', {})
    active = current['device_id'] == device.device_id
    if not active and previous.get('device_id') != device.device_id:
        raise HTTPError(403, message('invalidSession'))
    if action == 'revoke':
        c.execute('DELETE FROM app_settings WHERE key=?', (key,))
        return {'ok': True}
    if action == 'renew':
        if active and current['expires_at'] <= stamp:
            record = {'current': _issue(family, stamp), 'previous': current}
            c.execute('UPDATE app_settings SET value=? WHERE key=?', (json.dumps(record), key))
        return info | record['current']
    selected = current if active else previous
    deadline = selected['expires_at'] + (GRACE if action == 'receipt' else 0)
    if stamp >= deadline or (not active and action != 'receipt'):
        raise HTTPError(410, message('sessionExpiredRefreshTheSession'))
    return info | selected


def _receipts(info):
    expires = info['expires_at'] + GRACE
    return RECEIPTS + f"{expires:012d}:{info['account_id']}:{info['device_id']}:"


def receipt(c, info, operation):
    return read_json(c, _receipts(info) + 'op:' + operation)


def fingerprint(operation):
    encoded = json.dumps(operation.model_dump(exclude={'device'}), sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(encoded.encode()).hexdigest()


def remember(c, info, operation, note):
    op = operation.operation_id
    result = dict(note_id=note['id'], version=note['version'], updated=note['updated'], operation_id=op)
    prefix = _receipts(info)
    _insert(c, prefix + 'op:' + op, {'hash': fingerprint(operation), 'result': result})
    if operation.note_id is None:
        _insert(c, prefix + 'new:' + note['id'], op)
    return result


def creation_ids(c, info, notes):
    """Map new IDs to pending drafts without matching private note text."""
    if not notes:
        return
    prefix = _receipts(info) + 'new:'
    keys = [prefix + note['id'] for note in notes]
    rows = c.execute('SELECT key,value FROM app_settings WHERE key IN (' + ','.join('?' for _ in keys) + ')', keys)
    created = {key: json.loads(value) for key, value in rows}
    for note in notes:
        op = created.get(prefix + note['id'])
        if op:
            note['operation_id'] = op
