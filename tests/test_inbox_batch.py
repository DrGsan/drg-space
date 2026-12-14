"""Inbox pages share work with the badge, but chat receipts remain independent."""
import json
from types import SimpleNamespace

from tests.test_security import owner, reset
from tests.test_social import enabled
from tests.test_next_features import ok
from app import main as m, notifications
from app.chat_storage import cutoff
from app.database import Connection
from app.workspace_lifecycle import DELETE_PREFIX


def test_inbox_counts_across_pages_without_loading_a_payload_twice(monkeypatch):
    client, _, _ = owner()
    uid = ok(client.get('/api/me'))['id']
    stamp = m.now()
    rooms = [f'{i:016x}' for i in range(12)]
    actors = [f'{i:032x}' for i in range(12)]
    visible = {}
    with m.db() as c:
        for i, (sid, actor) in enumerate(zip(rooms, actors)):
            c.execute('INSERT INTO users(id,login,password,role,created) VALUES(?,?,?,?,?)',
                      (actor, f'person{i}', 'test', 'user', stamp))
            c.execute('INSERT INTO spaces(id,kind,name,owner_id,created) VALUES(?,?,?,?,?)',
                      (sid, 'family', 'Room', actor, stamp))
            for user in (actor, uid):
                c.execute('INSERT INTO space_members VALUES(?,?,?)', (sid, user, stamp))
        c.execute('DELETE FROM space_members WHERE user_id=? AND space_id=?', (uid, rooms[0]))
        c.execute('INSERT INTO app_settings(key,value) VALUES(?,?)',
                  (DELETE_PREFIX + rooms[1], json.dumps({'delete_at': stamp + 600})))
        for i in range(300):
            room = i % len(rooms)
            sid, actor = rooms[room], actors[room]
            created = cutoff(stamp) if i == 295 else stamp
            expires = stamp if i == 296 else 0
            mid = c.execute('INSERT INTO messages(space_id,sender_id,client_id,body,created,expires) VALUES(?,?,?,?,?,?)',
                            (sid, actor, f'message-{i}', 'Body', created, expires)).lastrowid
            payload = json.dumps({'space_id': sid, 'actor_id': actor, 'message_id': mid, 'marker': i})
            read = int(i % 11 == 0)
            nid = c.execute('INSERT INTO notifications(user_id,kind,payload,created,read) VALUES(?,?,?,?,?)',
                            (uid, 'message', payload, stamp, read)).lastrowid
            if room > 1 and i not in (295, 296):
                visible[nid] = (read, f'person{room}')

    queries, decoded = [], []
    execute = Connection._execute

    def trace(c, query, parameters=()):
        queries.append(query)
        return execute(c, query, parameters)

    def loads(raw):
        data = json.loads(raw)
        if isinstance(data, dict) and 'marker' in data:
            decoded.append(data['marker'])
        return data

    monkeypatch.setattr(Connection, '_execute', trace)
    monkeypatch.setattr(notifications, 'json', SimpleNamespace(loads=loads, dumps=json.dumps))
    for query, page in [('', range(nid, nid-100, -1)),
                        (f'?before={nid-99}', range(nid-100, nid-200, -1)),
                        (f'?after={nid-100}', range(nid-99, nid+1)),
                        (f'?after={nid}', ())]:
        queries.clear()
        decoded.clear()
        result = ok(client.get('/api/notifications' + query))
        assert result['cursor'] == nid
        assert result['unread'] == sum(not read for read, _ in visible.values())
        assert [row['id'] for row in result['items']] == [key for key in page if key in visible]
        for row in result['items']:
            read, login = visible[row['id']]
            assert row['read'] == bool(read) and row['payload']['actor_profile']['login'] == login
        assert len(decoded) == len(set(decoded))
        assert sum('FROM app_settings WHERE key IN' in sql for sql in queries) <= 1
        assert sum('LEFT JOIN user_presence' in sql for sql in queries) == int(bool(page))


def test_repeated_receipt_marks_late_alert_only_for_that_room(monkeypatch):
    client, _, _ = owner()
    enabled(client)
    uid = ok(client.get('/api/me'))['id']
    stamp = m.now()
    sid, other = 'a' * 16, 'b' * 16
    with m.db() as c:
        for room in (other, sid):
            c.execute('INSERT INTO spaces(id,kind,name,owner_id,created) VALUES(?,?,?,?,?)',
                      (room, 'family', 'Room', uid, stamp))
            c.execute('INSERT INTO space_members VALUES(?,?,?)', (room, uid, stamp))
            mid = c.execute('INSERT INTO messages(space_id,sender_id,client_id,body,created) VALUES(?,?,?,?,?)',
                            (room, uid, 'client-' + room, 'Body', stamp)).lastrowid

    def read():
        return ok(client.post(f'/api/chat/{sid}/read', json={'message_id': mid}))['read']

    assert read() == 0
    payload = json.dumps({'space_id': sid, 'message_id': mid})
    with m.db() as c:
        for kind, raw, created in [
            ('message', payload.replace(sid, r'\u0061' + sid[1:]), stamp),
            ('message', json.dumps({'space_id': other, 'message_id': mid, 'preview': sid}), stamp),
            ('message', json.dumps({'space_id': sid, 'message_id': True}), stamp),
            ('message', payload, stamp - notifications.RETENTION),
            ('call', payload, stamp),
        ]:
            c.execute('INSERT INTO notifications(user_id,kind,payload,created) VALUES(?,?,?,?)',
                      (uid, kind, raw, created))
    writes = []
    execute = Connection._execute

    def trace(c, query, parameters=()):
        cursor = execute(c, query, parameters)
        if query.startswith('INSERT INTO chat_reads'):
            writes.append(cursor.rowcount)
        return cursor

    monkeypatch.setattr(Connection, '_execute', trace)
    assert read() == 1
    assert read() == 0
    assert writes == [0, 0]
    with m.db() as c:
        states = c.execute('SELECT read FROM notifications WHERE user_id=? ORDER BY id', (uid,))
        assert [row[0] for row in states] == [1, 0, 0, 0, 0]
    assert ok(client.get('/api/notifications'))['unread'] == 1
