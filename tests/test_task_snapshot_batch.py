"""Bulk reminder reads keep list boundaries and revocation semantics."""
import json

from tests.test_security import m, owner, member, reset
from app import task_invitations, task_list_deletion, task_order
from app.database import Connection
from tests.test_task_lists import add, friend, listing, ok, share


def test_many_lists_keep_their_order_positions_and_bounded_reads(monkeypatch):
    client, _, _ = owner()
    uid = ok(client.get('/api/me'))['id']
    peer, _ = member(client)
    friend(client, peer)
    recipient = ok(peer.get('/api/me'))['id']
    stamp = m.now()
    # Creation order deliberately opposes the lexical order of the IDs.
    # A restored catalog can cross both the 64-key and 200-key read boundaries.
    ids = [f'list_{201-i:04d}' for i in range(201)]
    with m.db() as c:
        for i, lid in enumerate(ids):
            c.execute('INSERT INTO task_lists(id,owner_id,payload,created,updated) VALUES(?,?,?,?,?)',
                      (lid, uid, json.dumps({'name': lid}), stamp+i, stamp+i))
            for suffix in ('b', 'a'):
                tid = lid + suffix
                c.execute('INSERT INTO tasks VALUES(?,?,?,?,?,?)', (tid, uid, tid, '', 0, stamp))
                c.execute('INSERT INTO task_details(task_id,list_id,payload) VALUES(?,?,?)', (tid, lid, '{}'))
            task_order.save(c, lid, {lid+'a': len(ids)-i, lid+'b': i+1})
        for key, end in [('expired', stamp-1), ('current', stamp+3600)]:
            item = dict(id=key, sender_id=uid, recipient_id=recipient, list_id=ids[-1], expires=end)
            c.execute('INSERT INTO app_settings(key,value) VALUES(?,?)',
                      (task_invitations.key(ids[-1], key), json.dumps(item)))
    counts = []
    execute = Connection.execute

    def counted(self, sql, parameters=()):
        counts.append(sql)
        return execute(self, sql, parameters)

    monkeypatch.setattr(Connection, 'execute', counted)
    lists = ok(client.get('/api/task-lists'))
    assert lists[0]['is_default'] and [x['id'] for x in lists[1:]] == ids
    assert all(x['members'][0]['display_name'] == 'owner' for x in lists)
    assert not any(x['invitations'] for x in lists[:-1])
    assert [i['id'] for i in lists[-1]['invitations']] == ['current']
    assert lists[-1]['invitations'][0]['recipient']['id'] == recipient
    assert len(counts) < 45
    counts.clear()
    rows = ok(client.get('/api/tasks'))
    assert [(t['id'], t['position']) for t in rows] == [
        pair for i, lid in enumerate(ids) for pair in ((lid+'a', len(ids)-i), (lid+'b', i+1))]
    assert len(counts) < 45


def test_paused_list_is_private_and_retains_expired_tasks_while_other_lists_expire():
    c, _, _ = owner()
    guest, _ = member(c)
    friend(c, guest)
    lid = listing(c)['id']
    peer = ok(guest.get('/api/me'))['id']
    share(c, guest, lid, peer)
    keep = add(c, list_id=lid, done=True)['id']
    remove = add(c, done=True)['id']
    assert keep in {x['id'] for x in ok(guest.get('/api/tasks'))}
    with m.db() as db:
        db.execute('UPDATE task_details SET completed_at=? WHERE task_id IN (?,?)',
                   (m.now()-86401, keep, remove))
        task_list_deletion.schedule(db, {'id': lid}, m.now())
    assert lid not in {x['id'] for x in ok(guest.get('/api/task-lists'))}
    assert keep not in {x['id'] for x in ok(guest.get('/api/tasks'))}
    item = next(x for x in ok(c.get('/api/task-lists')) if x['id'] == lid)
    assert item['deletion'] and not item['can_manage']
    with m.db() as db:
        assert db.execute('SELECT id FROM tasks WHERE id=?', (keep,)).fetchone()
        assert not db.execute('SELECT id FROM tasks WHERE id=?', (remove,)).fetchone()
