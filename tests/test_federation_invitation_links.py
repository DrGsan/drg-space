"""Public card exchange grants friendship only after the two installations agree."""
import socket
import time
from threading import Thread
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from werkzeug.serving import make_server

from app.federation.actors import DeviceKeys
from app.federation import invitation_links as links
from app.federation.prototype import Intent
from app.federation.runtime import FederationRuntime
from app.http import Application
from tests.test_federation_runtime import databases, free_port
from tests.test_federation_storage import UID


@pytest.fixture
def nodes(databases, monkeypatch):
    nodes = {}
    for name in ('sender', 'friend'):
        port = free_port()
        web_port = free_port()
        origin = f'https://{name}.example:{web_port}'
        monkeypatch.setenv('FEDERATION_PUBLIC_URL', f'https://{name}.example:{port}')
        monkeypatch.delenv('FEDERATION_TLS_CERT', raising=False)
        monkeypatch.delenv('FEDERATION_TLS_KEY', raising=False)
        monkeypatch.delenv('FEDERATION_EXTERNAL_TLS', raising=False)
        db = databases()
        app = Application(name)
        main = SimpleNamespace(db=db.connection, data_cipher=db.cipher, DATA=db.root, PUBLIC_URL=origin,
                               app=app, protection=SimpleNamespace(rate=lambda *args: None))
        with db.connection() as connection:
            connection.execute('INSERT INTO users(id,login,password,settings,created,role) VALUES(?,?,?,?,?,?)',
                               (UID, name, 'test', '{}', 0, 'owner'))
        runtime = FederationRuntime(main)
        service = runtime.service
        keys = DeviceKeys.generate()
        device = keys.card(service.identity.descriptor.server_id, UID)
        with service.state.transaction() as connection:
            connection.execute("INSERT INTO metadata VALUES('enabled','true')")
            connection.execute('INSERT INTO devices VALUES(?,?,?,1)', (UID, device.device_id, device.model_dump_json()))
        service.local_user = lambda owner=False: UID
        service.on_enable = None
        nodes[origin] = SimpleNamespace(runtime=runtime, service=service, keys=keys, device=device, port=port, web_port=web_port, origin=origin,
                                        client=app.test_client())
    original = socket.getaddrinfo
    monkeypatch.setattr(socket, 'getaddrinfo', lambda host,*args,**kw: original(
        '127.0.0.1' if host in ('sender.example','friend.example') else host,*args,**kw))

    web_servers = []
    try:
        for node in nodes.values():
            node.service.transport.private_origins = {
                other.origin: {'127.0.0.1'} for other in nodes.values() if other is not node
            }
            for other in nodes.values():
                node.service.transport.context.load_verify_locations(cadata=other.runtime.certificate)
            root = node.runtime.main.DATA
            cert, key = root/'web-cert.pem', root/'web-key.pem'
            cert.write_text(node.runtime.certificate)
            key.touch(mode=0o600)
            key.write_bytes(node.runtime.private)
            web = make_server('127.0.0.1', node.web_port, node.runtime.main.app, ssl_context=(str(cert),str(key)))
            worker = Thread(target=web.serve_forever, daemon=True)
            worker.start()
            web_servers.append((web,worker))
        yield list(nodes.values())
    finally:
        for web,worker in web_servers:
            web.shutdown()
            worker.join(timeout=5)
            web.server_close()
        for node in nodes.values():
            node.runtime.stop()


def issue(sender, friend):
    reply = sender.client.post(links.LOCAL_PATH, json={'recipient':friend.origin,'device_id':sender.device.device_id})
    assert reply.status_code == 200, reply.json
    query = parse_qs(urlsplit(reply.json['url']).fragment)
    assert set(query) == {'friend-link','issuer'}
    token = query['friend-link'][0]
    assert query['issuer'] == [sender.origin]
    with sender.service.state.transaction() as connection:
        saved = connection.execute('SELECT subject FROM challenges WHERE id=?',(links.token_id(token),)).fetchone()[0]
        assert token not in saved
    return reply.json['id'], token


def resolve(sender, friend, token, action):
    return friend.client.post(links.LOCAL_PATH+'/resolve', json={'issuer':sender.origin,'token':token,
                              'action':action,'device_id':friend.device.device_id})


def test_invitation_links_connect_two_real_mtls_listeners(nodes, monkeypatch):
    sender,friend = nodes
    invite_id,token = issue(sender,friend)
    assert resolve(sender,friend,token,'inspect').json['issuer']['profile']['login'] == 'sender'
    submitted = resolve(sender,friend,token,'claim')
    assert submitted.status_code == 200, submitted.json
    code = submitted.json['code']
    assert len(code) == 8 and submitted.json['approved'] is False
    listing = sender.client.get(links.LOCAL_PATH).json['links']
    assert listing[0]['status'] == 'claimed' and 'code' not in listing[0]
    assert sender.client.post(links.LOCAL_PATH+'/'+invite_id+'/approve', json={'code':'999999999'}).status_code == 403
    approved = sender.client.post(links.LOCAL_PATH+'/'+invite_id+'/approve', json={'code':code})
    assert approved.status_code == 200, approved.json
    receipt = resolve(sender,friend,token,'receipt')
    assert receipt.status_code == 200 and receipt.json['approved'] is True
    assert friend.client.post('/api/federation/contacts/import',json={'package':receipt.json['issuer'],'confirmed':True}).status_code == 200

    for node,other in ((sender,friend),(friend,sender)):
        monkeypatch.setenv('FEDERATION_BIND_PORT',str(node.port))
        node.runtime.refresh()
        node.service.transport.private_origins[other.runtime.origin] = {'127.0.0.1'}
    peer_id = sender.device.server_id
    requested = friend.client.post('/api/federation/prepare',json={'peer_id':peer_id,'device_id':friend.device.device_id,
                                    'target_actor_id':UID,'operation':'accept_link','payload':{'link_id':invite_id}})
    assert requested.status_code == 200, requested.json
    intent = Intent.model_validate(requested.json['intent'])
    proof = friend.keys.sign(friend.device,peer_id,intent.model_dump(),int(time.time()))
    result = friend.client.post('/api/federation/send',json={'peer_id':peer_id,'intent':intent.model_dump(),'proof':proof})
    assert result.status_code == 200, result.json
    for node in nodes:
        with node.service.state.transaction() as connection:
            assert connection.execute('SELECT status FROM contacts').fetchone()[0] == 'accepted'
    assert resolve(sender,friend,token,'claim').status_code == 410
    assert resolve(sender,friend,token,'receipt').json['approved'] is True


def test_expiry_and_cancellation_leave_no_contact(nodes, monkeypatch):
    sender,friend = nodes
    invite_id,token = issue(sender,friend)
    reply = sender.client.post(links.LOCAL_PATH+'/'+invite_id+'/cancel',json={})
    assert reply.status_code == 200
    assert resolve(sender,friend,token,'claim').status_code == 410
    _,token = issue(sender,friend)
    original = time.time()
    monkeypatch.setattr(links.time,'time',lambda: original+links.LIFETIME+1)
    assert resolve(sender,friend,token,'inspect').status_code == 410
    for node in nodes:
        with node.service.state.transaction() as connection:
            assert connection.execute('SELECT COUNT(*) FROM contacts').fetchone()[0] == 0
