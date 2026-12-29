"""Private browser copies. Exercise actual HTTP sessions and application DB."""
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from tests.test_security import owner, member, reset, share
from tests.test_note_members import trusted_member, invite
from tests.test_admin import backup, headers
from app import main as m
from app import offline_devices as devices


def post(c, action, status=200, **body):
    response = c.post('/api/offline/' + action, json=body)
    assert response.status_code == status, response.text
    return response.json()


def operation(device, note=None, **changes):
    return dict(device=device, operation_id=str(uuid4()), title='Travel', body='First 🦊\n\nSecond',
                note_id=note['id'] if note else None, version=note['version'] if note else None) | changes


def check(c, device, operation):
    return post(c, 'receipt', device=device, operation_id=operation['operation_id'])['receipt']


def test_lost_response_two_tabs_retry_create_and_edit_once():
    c, _, _ = owner()
    device = post(c, 'register')
    op = operation(device)
    assert check(c, device, op) is None
    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = list(pool.map(lambda _: post(c, 'apply', **op), range(2)))
    assert a == b == check(c, device, op)
    assert a['version'] == 1 and 'body' not in a and 'title' not in a
    assert len(c.get('/api/notes').json()) == 1
    page, = post(c, 'sync', device=device)['notes']
    assert page['operation_id'] == op['operation_id'] and page['id'] == a['note_id']
    assert page['body'] == op['body']
    change = operation(device, page, body='New')
    result = post(c, 'apply', **change)
    assert result['version'] == 2
    assert post(c, 'apply', **change) == check(c, device, change) == result
    assert post(c, 'apply', 409, **(change | {'title': 'Other'}))['code'] == 'offlineOperationMismatch'
    stale = operation(device, page, body='Do not overwrite')
    post(c, 'apply', 409, **stale)
    assert check(c, device, stale) is None
    assert len(c.get('/api/notes/' + page['id'] + '/history').json()) == 1
    current, = post(c, 'sync', device=device, check_only=True, known=[page['id']])['checked']
    assert current['body'] == 'New' and current['version'] == 2


def test_registration_account_csrf_origin_and_device_revocation():
    c, _, _ = owner()
    guest, _ = member(c)
    device = post(c, 'register')
    identity = post(c, 'identity')
    assert all(device[key] == identity[key] for key in ('account_id', 'installation', 'generation'))
    assert identity['valid_until'] - identity['server_time'] == 86400
    request = operation(device)
    post(c, 'apply', **request)
    for name in ('installation', 'generation', 'account_id', 'device_id'):
        post(c, 'sync', 403, device=device | {name: '0' * len(device[name])})
    post(guest, 'renew', 403, device=device)
    post(guest, 'apply', 403, **request)
    other = post(c, 'register')
    assert check(c, other, request) is None
    assert 'operation_id' not in post(c, 'sync', device=other)['notes'][0]
    post(c, 'revoke', device=device)
    for action in ('renew', 'sync'):
        post(c, action, 403, device=device)
    post(c, 'receipt', 403, device=device, operation_id=request['operation_id'])
    post(c, 'apply', 403, **request)
    del c.headers['x-csrf-token']
    post(c, 'register', 403)
    post(c, 'apply', 403, **operation(other))


def test_lost_access_even_without_version_bump_hides_receipt_and_content():
    c, _, _ = owner()
    device = post(c, 'register')
    op = operation(device)
    result = post(c, 'apply', **op)
    nid = result['note_id']
    for mode in ('lock', 'temporary'):
        assert c.post('/api/notes/' + nid + '/lock', json={'mode': mode}).status_code == 200
        data = post(c, 'sync', device=device, known=[nid])
        assert data['checked'] == data['notes'] == [] and data['revoked'] == [nid]
        post(c, 'receipt', 404, device=device, operation_id=op['operation_id'])
        post(c, 'apply', 404, **op)
        post(c, 'apply', 404, **operation(device, note_id=nid, version=1))
    assert c.get('/api/notes/' + nid).json()['version'] == 1


def test_eligible_private_pages_only_and_known_outside_first_page():
    c, _, _ = owner()
    guest, _ = trusted_member(c)
    device = post(c, 'register')

    def make(account=c, **kwargs):
        r = account.post('/api/notes', json={'title': 'Saved', 'body': 'Plain', **kwargs})
        assert r.status_code == 200, r.text
        return r.json()['id']

    shared, public, parent = make(), make(), make()
    invite(c, shared, 'friend')
    share(c, public, 'public')
    invalid = [shared, public, parent, make(parent_id=parent), make(guest),
               make(blocks=[{'type': 'heading', 'content': 'Plain'}]),
               make(blocks=[{'type': 'paragraph', 'props': {'title': 'Rich'}}]),
               make(blocks=[{'type': 'paragraph', 'content': [{'type': 'text', 'text': 'Plain', 'styles': {'bold': True}}]}]),
               make(blocks=[{'type': 'paragraph', 'content': 'different'}]),
               make(body='![](https://example.test/a.jpg)')]
    valid = [make() for _ in range(13)]
    snapshot = post(c, 'sync', device=device)
    assert snapshot['cursor']
    older = next(nid for nid in valid if nid not in {n['id'] for n in snapshot['notes']})
    data = post(c, 'sync', device=device, known=[older, *invalid])
    assert [n['id'] for n in data['checked']] == [older]
    assert set(data['revoked']) == set(invalid)
    seen = []
    while True:
        seen.extend(n['id'] for n in data['notes'])
        if not data['cursor']:
            break
        data = post(c, 'sync', device=device, cursor=data['cursor'])
    assert sorted(seen) == sorted(valid)
    for nid in invalid:
        post(c, 'apply', 404, **operation(device, note_id=nid, version=1))


def test_simple_block_preserves_ids_and_title_only_edits():
    c, _, _ = owner()
    device = post(c, 'register')
    blocks = [{'type': 'paragraph', 'id': 'existing', 'children': [],
               'props': {'textAlignment': 'left', 'textColor': 'default', 'backgroundColor': 'default',
                         'title': '', 'description': '', 'url': ''},
               'content': [{'type': 'text', 'text': 'Line', 'styles': {}}]},
              {'type': 'paragraph', 'id': 'final', 'children': [], 'content': []}]
    doc = c.post('/api/notes', json=dict(title='Doc', body='Line', blocks=blocks)).json()
    item, = post(c, 'sync', device=device)['notes']
    assert item['body'] == 'Line\n\n'
    post(c, 'apply', **operation(device, item, body=item['body']))
    path = '/api/notes/' + doc['id']
    saved = c.get(path).json()
    assert saved['body'] == 'Line' and saved['blocks'] == blocks
    post(c, 'apply', **operation(device, saved, body='Line\n\nChanged'))
    updated = c.get(path).json()
    assert updated['blocks'][0] == blocks[0]
    assert updated['blocks'][1]['id'] == 'final'
    assert updated['blocks'][1]['content'][0]['text'] == 'Changed'


def test_quota_failure_rolls_back_receipt_and_history():
    c, _, _ = owner()
    device = post(c, 'register')
    op = operation(device)
    nid = post(c, 'apply', **op)['note_id']
    change = operation(device, note_id=nid, version=1, body='More' * 1000)
    with m.db() as db:
        db.execute('UPDATE user_limits SET limit_bytes=used_bytes WHERE user_id=?', (device['account_id'],))
    post(c, 'apply', 413, **change)
    assert check(c, device, change) is None
    assert c.get('/api/notes/' + nid).json()['version'] == 1
    assert c.get('/api/notes/' + nid + '/history').json() == []
    with m.db() as db:
        db.execute('UPDATE user_limits SET limit_bytes=NULL WHERE user_id=?', (device['account_id'],))
    assert post(c, 'apply', **change)['version'] == 2


def test_expiry_retention_renewal_and_account_cleanup(monkeypatch):
    c, _, _ = owner()
    clock = [m.now()]
    # Keep real session deadlines intact while advancing the offline clock.
    monkeypatch.setattr(devices, 'LIFETIME', 10)
    monkeypatch.setattr(devices, 'GRACE', 10)
    monkeypatch.setattr(m, 'now', lambda: clock[0])
    device = post(c, 'register')
    request = operation(device)
    result = post(c, 'apply', **request)
    clock[0] += 10
    post(c, 'sync', 410, device=device)
    fresh = post(c, 'renew', device=device)
    assert fresh['device_id'] != device['device_id']
    assert post(c, 'renew', device=device)['device_id'] == fresh['device_id']
    post(c, 'apply', 410, **request)
    assert check(c, device, request) == result
    clock[0] += 10
    post(c, 'receipt', 410, device=device, operation_id=request['operation_id'])
    with m.db() as db:
        devices.purge(db, clock[0])
        assert not db.execute('SELECT key FROM app_settings WHERE key LIKE ?', (devices.RECEIPTS+'%',)).fetchone()
    renewed = post(c, 'renew', device=fresh)
    post(c, 'apply', **operation(renewed))
    with m.db() as db:
        devices.clear_owner(db, device['account_id'])
        assert not db.execute('SELECT key FROM app_settings WHERE key LIKE ? AND key<>?',
                              (devices.PREFIX+'%', devices.GENERATION)).fetchone()
    post(c, 'renew', 403, device=renewed)


def test_portable_restore_invalidates_generation_and_receipts():
    c, _, _ = owner()
    device = post(c, 'register')
    post(c, 'apply', **operation(device))
    archive = backup(c)
    r = c.post('/api/admin/backups/restore', content=archive, headers=headers())
    assert r.status_code == 200, r.text
    with m.db() as db:
        assert not db.execute('SELECT key FROM app_settings WHERE key LIKE ?', (devices.PREFIX+'%',)).fetchone()
        fresh = devices.identity(db, device['account_id'], m.now())
        assert fresh['generation'] != device['generation']
        assert fresh['installation'] == device['installation']
        assert db.execute('SELECT COUNT(*) FROM notes').fetchone()[0] == 1


def test_invalid_edits_and_extra_fields_are_rejected_without_receipts():
    c, _, _ = owner()
    device = post(c, 'register')
    op = operation(device)
    for invalid in ({'note_id': 'unknown'}, {'version': 1}, {'version': False}, {'title': ' '},
                    {'parent_id': 'nested'}, {'space_id': 'family'}, {'blocks': []},
                    {'body': '/api/notes/AAAAAAAAAAAAAAAA/files/BBBBBBBBBBBBBBBB'},
                    {'body': 'a\n\n' * 2000}, {'body': 'x' * 200001}):
        post(c, 'apply', 422, **(op | invalid))
    assert check(c, device, op) is None
    post(c, 'sync', 422, device=device, known=['x'] * 51)
    post(c, 'sync', 422, device=device, cursor='bad-cursor')
    assert c.get('/api/notes').json() == []
    assert c.put('/api/modules', json={'enabled': {'notes': False}}).status_code == 200
    post(c, 'sync', 403, device=device)
    post(c, 'apply', 403, **op)


def test_paging_skips_rich_batch_and_does_not_forget_known_older_page():
    c, _, _ = owner()
    device = post(c, 'register')
    uid, stamp = device['account_id'], m.now()
    rows = [('doc' + str(i).zfill(2), uid, 'Text', 'Paragraph', stamp, stamp,
             '[{"type":"heading","content":"Paragraph"}]' if i < 10 else None)
            for i in range(63)]
    with m.db() as db:
        db.executemany('INSERT INTO notes(id,user_id,title,body,created,updated,blocks) VALUES(?,?,?,?,?,?,?)', rows)
    first = post(c, 'sync', device=device, known=['doc62'])
    assert first['checked'][0]['id'] == 'doc62' and first['notes'] == [] and first['cursor']
    titles = []
    cursor = first['cursor']
    while cursor:
        batch = post(c, 'sync', device=device, cursor=cursor)
        titles.extend(note['id'] for note in batch['notes'])
        cursor = batch['cursor']
    assert titles == [row[0] for row in rows[10:]]
    share(c, 'doc62', 'public')
    assert post(c, 'sync', device=device, known=['doc62'])['revoked'] == ['doc62']
