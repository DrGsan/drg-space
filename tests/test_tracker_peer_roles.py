"""Verify the tracker through the ordinary owner API and two real mTLS listeners."""
import time
from urllib.parse import urlencode

from app.federation.actors import verify_result
from app.http import HTTPError
from app.modules.tracker import create_tracker_router
from tests.test_federation_messages import peers
from tests.test_federation_runtime import databases


def fail(status, message):
    raise HTTPError(status, message)


def api(node, method, path, body=None, *, status=200):
    kwargs = {'json': body} if body is not None else {}
    response = node.client.open(path, method=method, **kwargs)
    assert response.status_code == status, (method, path, response.json)
    return response.json


def remote(sender, owner, operation, payload, *, status=200):
    peer_id = owner.device.server_id
    ready = api(sender, 'POST', '/api/federation/prepare', {
        'peer_id': peer_id, 'device_id': sender.device.device_id,
        'target_actor_id': owner.uid, 'operation': operation, 'payload': payload,
    })
    intent = ready['intent']
    stamp = int(time.time())
    proof = sender.keys.sign(sender.device, peer_id, intent, stamp)
    result = api(sender, 'POST', '/api/federation/send',
                 {'peer_id': peer_id, 'intent': intent, 'proof': proof}, status=status)
    if status != 200:
        return result
    verify_result(owner.service.identity.descriptor, sender.device, intent, result, int(time.time()))
    return sender.keys.open(result, intent)


def test_project_roles_and_comments_across_both_servers(peers):
    for node in peers:
        with node.db.connection() as c:
            c.execute('UPDATE users SET settings=? WHERE id=?', ('{"modules":{"tracker":true}}', node.uid))
        router = create_tracker_router(node.db.connection, lambda request, uid=node.uid: {'user_id': uid},
                                       lambda: int(time.time()), fail, lambda *args, **kwargs: None, node.db.root)
        node.runtime.main.app.include_router(router)

    for owner, guest in (peers, peers[::-1]):
        project = api(owner, 'POST', '/api/tracker/projects', {'name': 'Project on '+owner.name, 'key': 'TEAM'})
        private = api(owner, 'POST', '/api/tracker/projects', {'name': 'Private project', 'key': 'PRIV'})
        project_url = '/api/tracker/projects/' + project['id']
        issue = api(owner, 'POST', project_url+'/issues', {'title': 'Owner task'})
        secret = api(owner, 'POST', '/api/tracker/projects/'+private['id']+'/issues', {'title': 'Private task'})
        issue_url = '/api/tracker/issues/' + issue['id']
        api(owner, 'POST', issue_url+'/comments', {'body': 'Owner comment'})
        member = {'actor_id': guest.uid, 'peer_id': guest.device.server_id}
        api(owner, 'POST', project_url+'/members', member | {'role': 'manager'}, status=422)
        api(owner, 'POST', project_url+'/members', member | {'role': 'viewer'})

        def shared_project():
            return remote(guest, owner, 'tracker_catalog', {})['projects']

        invitations = shared_project()
        assert [(p['id'], p['pending']) for p in invitations] == [(project['id'], True)]
        address = {'project_id': project['id'], 'revision': invitations[0]['grant_revision']}
        read = {'issue_id': issue['id']}
        remote(guest, owner, 'tracker_issue_read', address | read, status=403)
        accepted = remote(guest, owner, 'tracker_accept', address)
        assert accepted['role'] == 'viewer' and not accepted['manage']
        assert remote(guest, owner, 'tracker_issue_read', address | read)['comments'][0]['body'] == 'Owner comment'
        remote(guest, owner, 'tracker_issue_create', address | {'data': {'title': 'Viewer write'}}, status=403)
        remote(guest, owner, 'tracker_issue_update', address | read | {'data': {'version': 1, 'title': 'Viewer edit'}}, status=403)
        remote(guest, owner, 'tracker_comment', address | read | {'body': 'Viewer comment'}, status=403)
        remote(guest, owner, 'tracker_issue_read', address | {'issue_id': secret['id']}, status=403)

        api(owner, 'POST', project_url+'/members', member | {'role': 'editor'})
        remote(guest, owner, 'tracker_issue_read', address | read, status=403)
        current, = shared_project()
        assert current['role'] == 'editor' and not current['pending'] and not current['manage']
        address['revision'] = current['grant_revision']
        item = remote(guest, owner, 'tracker_issue_create', address | {'data': {'title': 'Guest task'}})
        assert item['author_id'] == guest.uid and item['author_peer'] == guest.device.server_id
        edited = remote(guest, owner, 'tracker_issue_update', address | read | {'data': {'version': 1, 'title': 'Edited by guest'}})
        assert api(owner, 'GET', issue_url)['title'] == edited['title'] == 'Edited by guest'
        remote(guest, owner, 'tracker_comment', address | read | {'body': 'Guest comment'})
        assert {entry['body'] for entry in api(owner, 'GET', issue_url)['comments']} == {'Owner comment', 'Guest comment'}
        assert {entry['body'] for entry in remote(guest, owner, 'tracker_issue_read', address | read)['comments']} == {'Owner comment', 'Guest comment'}

        api(owner, 'DELETE', project_url+'/members/'+guest.uid+'?'+urlencode({'peer_id': guest.device.server_id}))
        assert shared_project() == []
        remote(guest, owner, 'tracker_issue_read', address | read, status=403)
        remote(guest, owner, 'tracker_comment', address | read | {'body': 'Revoked comment'}, status=403)
        assert len(api(owner, 'GET', issue_url)['comments']) == 2
