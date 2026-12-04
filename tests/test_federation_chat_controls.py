"""Verify conversation controls without affecting the other server's copy."""
import json
import time
from uuid import uuid4

from app.federation.messages import notice_message
from tests.test_federation_messages import deliver, endpoint, peers
from tests.test_federation_runtime import databases


def test_alias_search_mute_and_history_are_private_to_the_viewer(peers):
    alice, bob = peers
    own = endpoint(alice)
    partner = endpoint(bob)
    stamp = int(time.time())
    pref = bob.client.put(own+'/preferences', json={'nickname': 'Алиса из Space', 'favorite': True, 'pinned': True})
    assert pref.status_code == 200 and pref.json['pinned']
    chat = bob.client.get('/api/federation/chats').json['items'][0]
    assert (chat['name'], chat['profile_name'], chat['favorite']) == ('Алиса из Space', 'alice', True)
    assert alice.client.get('/api/federation/chats').json['items'][0]['nickname'] == ''

    message = {'message_id':uuid4().hex,'text':'Искомая строка'}
    assert deliver(alice,bob,message).status_code == 200
    assert deliver(alice,bob,message).status_code == 200
    assert [row['body'] for row in bob.client.get(own+'/search', query_string={'q':'СТРОКА'}).json['items']] == ['Искомая строка']
    with bob.db.connection() as c:
        rows = c.execute("SELECT payload FROM notifications WHERE kind='federation_message'").fetchall()
        assert len(rows) == 1
        notice = json.loads(rows[0][0])
        assert notice['actor'] == 'Алиса из Space' and notice_message(c,bob.uid,notice,stamp,delivery=True)

    muted = bob.client.put(own+'/preferences', json={'mute_seconds':3600})
    assert muted.status_code == 200 and muted.json['mute_until'] >= stamp+3600
    assert deliver(alice,bob,{'message_id':uuid4().hex,'text':'Без уведомления'}).status_code == 200
    with bob.db.connection() as c:
        assert c.execute("SELECT COUNT(*) FROM notifications WHERE kind='federation_message'").fetchone()[0] == 1
        assert notice_message(c,bob.uid,notice,stamp,delivery=True) is None
        c.execute('UPDATE federation_messages SET created=? WHERE id=?',(stamp-172800,notice['message_id']))

    timer = bob.client.put(own+'/preferences', json={'retention':86400})
    assert timer.status_code == 200 and timer.json['history_version'] == 1
    assert [row['body'] for row in bob.client.get(own).json['items']] == ['Без уведомления']
    assert len(alice.client.get(partner).json['items']) == 2
    cleared = bob.client.delete(own+'/history')
    assert cleared.status_code == 200 and cleared.json['history_version'] == 2
    assert bob.client.get(own).json['items'] == []
    assert len(alice.client.get(partner).json['items']) == 2
    assert bob.client.put(own+'/preferences', json={'nickname': ''}).status_code == 200
    assert bob.client.get('/api/federation/chats').json['items'][0]['name'] == 'alice'

    with bob.runtime.state.transaction() as c:
        c.execute("UPDATE contacts SET status='blocked' WHERE user_id=?", (bob.uid,))
    assert bob.client.put(own+'/preferences', json={'nickname':'Новый'}).status_code == 403
    assert bob.client.delete(own+'/history').status_code == 403
