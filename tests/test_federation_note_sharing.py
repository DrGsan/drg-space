"""The owner's Share menu and a second installation see the same page rights."""
import base64
import time
from types import SimpleNamespace
from uuid import uuid4

from pycrdt import Map

from app.collaboration import load_doc
from app.federation.actors import verify_result
from app.federation.notes import outbound_note_ids
from app.http import HTTPError
from tests.test_federation_messages import peers
from tests.test_federation_runtime import databases


def fail(status, message):
    raise HTTPError(status, message)


def page(owner, parent=None):
    nid = uuid4().hex[:16]
    with owner.db.connection() as c:
        c.execute('INSERT INTO notes(id,user_id,parent_id,title,body,created,updated) VALUES(?,?,?,?,?,?,?)',
                  (nid, owner.uid, parent, 'Shared note', '', 1, 1))
    return nid


def grant(owner, friend, nid, role, *, status=200):
    response = owner.client.post('/api/federation/grants', json={
        'peer_id': friend.device.server_id, 'actor_id': friend.uid, 'note_id': nid, 'role': role})
    assert response.status_code == status, response.text
    return response.json


def menu(owner, nid):
    response = owner.client.get('/api/federation/grants', query_string={'note_id': nid})
    assert response.status_code == 200, response.text
    return response.json


def outgoing(owner):
    with owner.db.connection() as c:
        return outbound_note_ids(c, owner.uid)


def remote(friend, owner, operation, payload=None, *, status=200):
    server = owner.service.identity.descriptor
    prepared = friend.client.post('/api/federation/prepare', json={
        'peer_id': server.server_id, 'device_id': friend.device.device_id, 'target_actor_id': owner.uid,
        'operation': operation, 'payload': payload or {}})
    assert prepared.status_code == 200, prepared.text
    intent = prepared.json['intent']
    proof = friend.keys.sign(friend.device, server.server_id, intent, int(time.time()))
    response = friend.client.post('/api/federation/send', json={
        'peer_id': server.server_id, 'intent': intent, 'proof': proof})
    assert response.status_code == status, response.text
    if status == 200:
        verify_result(server, friend.device, intent, response.json, int(time.time()))
        return friend.keys.open(response.json, intent)


def test_share_branch_edit_downgrade_and_revoke(peers):
    owner, friend = peers
    owner.service.m.fail = fail
    events = []

    async def publish(nid, *_):
        events.append(nid)

    owner.service.m.realtime_router = SimpleNamespace(publication_update=publish)
    root = page(owner)
    child, denied = page(owner, root), page(owner, root)
    specific = page(owner, child)
    other = page(owner)
    assert outgoing(owner) == set()
    grant(owner, friend, root, 'editor')
    grant(owner, friend, denied, 'none')
    grant(owner, friend, specific, 'viewer')
    grant(owner, friend, other, 'viewer')
    assert outgoing(owner) == {root, child, specific, other}
    rule = {'actor_id': friend.uid, 'peer_id': friend.device.server_id, 'role': 'editor', 'active': 1}
    assert menu(owner, root) == {'grants': [rule | {'revision': 1}],
                                 'effective_grants': [rule | {'inherited': False}]}
    assert menu(owner, child) == {'grants': [], 'effective_grants': [rule | {'inherited': True}]}
    catalog = remote(friend, owner, 'catalog')['notes']
    assert {row['id']: row['role'] for row in catalog} == {
        root: 'editor', child: 'editor', specific: 'viewer', other: 'viewer'}
    remote(friend, owner, 'read', {'note_id': denied, 'revision': 1}, status=403)
    access = {'note_id': child, 'revision': 1}
    result = remote(friend, owner, 'read', access)
    doc = load_doc(base64.b64decode(result['state']))
    before = doc.get_state()
    doc.get('meta', type=Map)['title'] = 'Edited from another server'
    update = access | {'epoch': result['epoch'], 'update': base64.b64encode(doc.get_update(before)).decode()}
    remote(friend, owner, 'update', update)
    assert events == [child]
    with owner.db.connection() as c:
        assert c.execute('SELECT title FROM notes WHERE id=?', (child,)).fetchone()[0] == 'Edited from another server'
    with friend.db.connection() as c:
        assert c.execute('SELECT COUNT(*) FROM notes').fetchone()[0] == 0
    grant(owner, friend, root, 'viewer')
    assert menu(owner, child)['effective_grants'] == [rule | {'inherited': True, 'role': 'viewer'}]
    remote(friend, owner, 'update', update | {'revision': 2}, status=403)
    assert remote(friend, owner, 'read', access | {'revision': 2})['role'] == 'viewer'
    grant(owner, friend, root, 'none')
    assert outgoing(owner) == {other}
    assert menu(owner, specific)['effective_grants'] == [rule | {'role': 'none', 'active': 0, 'inherited': True}]
    remote(friend, owner, 'read', {'note_id': specific, 'revision': 1}, status=403)
    assert [row['id'] for row in remote(friend, owner, 'catalog')['notes']] == [other]
    grant(owner, friend, specific, 'viewer')
    assert remote(friend, owner, 'read', {'note_id': specific, 'revision': 1})['parent_id'] is None
    grant(owner, friend, root, 'editor')
    assert outgoing(owner) == {root, child, specific, other}
    assert menu(owner, specific)['effective_grants'] == [rule | {'role': 'viewer', 'inherited': False}]
    assert menu(owner, denied)['effective_grants'] == [rule | {'role': 'none', 'active': 0, 'inherited': False}]


def test_sender_contact_and_branch_boundaries(peers):
    owner, friend = peers
    owner.service.m.fail = fail
    root = page(owner)
    child = page(owner, root)
    grant(owner, friend, root, 'commenter', status=403)
    grant(friend, owner, root, 'editor', status=403)
    grant(owner, friend, child, 'viewer')
    assert outgoing(owner) == {child}
    with owner.db.connection() as c:
        c.execute('UPDATE notes SET locked=1 WHERE id=?', (root,))
    assert outgoing(owner) == set()
    assert remote(friend, owner, 'catalog')['notes'] == []
    grant(owner, friend, root, 'viewer', status=403)
    grant(owner, friend, child, 'editor', status=403)
    with owner.db.connection() as c:
        c.execute('UPDATE notes SET locked=0 WHERE id=?', (root,))
        c.execute("UPDATE federation_contacts SET status='confirmed' WHERE user_id=?", (owner.uid,))
    grant(owner, friend, root, 'viewer', status=403)
    assert outgoing(owner) == set()


def test_revoke_is_per_recipient_and_cannot_reassign_another_manager(peers):
    owner, friend = peers
    owner.service.m.fail = fail
    root = page(owner)
    child = page(owner, root)
    grant(owner, friend, root, 'editor')
    grant(owner, friend, child, 'viewer')
    other, manager = uuid4().hex, uuid4().hex
    peer_id = friend.device.server_id
    with owner.runtime.state.transaction() as c:
        c.execute('INSERT INTO users(id,login,password,settings,created,role) VALUES(?,?,?,?,?,?)',
                  (manager, 'other-manager', 'test', '{}', 0, 'member'))
        for uid, actor in ((owner.uid, other), (manager, friend.uid)):
            card = friend.keys.card(peer_id, actor)
            c.execute("INSERT INTO contacts VALUES(?,?,?,?,'accepted','')",
                      (uid, peer_id, actor, card.model_dump_json()))
        c.execute("INSERT INTO grants VALUES(?,?,?,?,?,'editor',1,1)",
                  (child, owner.uid, peer_id, other, friend.device.device_id))
        c.execute('UPDATE grants SET owner_id=? WHERE note_id=? AND actor_id=?', (manager, child, friend.uid))
    data = menu(owner, child)
    assert [g['actor_id'] for g in data['grants']] == [other]
    assert [g['actor_id'] for g in data['effective_grants']] == [other]
    grant(owner, friend, child, 'editor', status=403)
    grant(owner, friend, root, 'none')
    assert outgoing(owner) == {child}
    with owner.runtime.state.transaction() as c:
        assert {tuple(row) for row in c.execute(
            'SELECT owner_id,actor_id,role,revision FROM grants WHERE note_id=?', (child,))} == {
                (owner.uid, other, 'editor', 1), (manager, friend.uid, 'viewer', 1)}
