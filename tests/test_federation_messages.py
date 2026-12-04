"""Text delivery, durable retries and access for two authenticated Space peers."""
import json
import socket
import time
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.federation.actors import DeviceKeys
from app.federation.runtime import FederationRuntime
from app.http import Application
from tests.test_federation_runtime import databases, free_port


@pytest.fixture(params=['sqlite', 'postgres'])
def peers(databases, monkeypatch, request):
    nodes = []
    for name in ('alice','bob'):
        port = free_port()
        origin = f'https://{name}.example'
        monkeypatch.setenv('FEDERATION_PUBLIC_URL', f'{origin}:{port}')
        monkeypatch.delenv('FEDERATION_TLS_CERT', raising=False)
        monkeypatch.delenv('FEDERATION_TLS_KEY', raising=False)
        monkeypatch.delenv('FEDERATION_EXTERNAL_TLS', raising=False)
        db = databases(request.param)
        app = Application(name)
        uid = uuid4().hex
        with db.connection() as conn:
            conn.execute('INSERT INTO users(id,login,password,settings,created,role) VALUES(?,?,?,?,?,?)',
                         (uid,name,'test','{"modules":{"chat":true}}',0,'owner'))
        runtime = FederationRuntime(SimpleNamespace(db=db.connection, data_cipher=db.cipher, DATA=db.root, PUBLIC_URL=origin, app=app, protection=SimpleNamespace(rate=lambda *args,**kwargs:None)))
        keys = DeviceKeys.generate()
        device = keys.card(runtime.service.identity.descriptor.server_id, uid)
        runtime.service.local_user = lambda owner=False, user=uid: user
        nodes.append(SimpleNamespace(runtime=runtime, service=runtime.service, keys=keys, device=device, port=port,
                                     name=name, uid=uid, db=db, client=app.test_client()))
    original=socket.getaddrinfo
    monkeypatch.setattr(socket,'getaddrinfo',lambda host,*args,**kw: original(
        '127.0.0.1' if host in ('alice.example','bob.example') else host,*args,**kw))
    try:
        for node, peer in (nodes, nodes[::-1]):
            identity = peer.service.identity.descriptor
            with node.runtime.state.transaction() as conn:
                conn.execute("INSERT INTO metadata VALUES('enabled','true')")
                conn.execute('INSERT INTO devices VALUES(?,?,?,1)', (node.uid,node.device.device_id,node.device.model_dump_json()))
                conn.execute('INSERT INTO peers VALUES(?,?,?,1)', (identity.server_id,identity.model_dump_json(),peer.service.transport_public['fingerprint']))
                conn.execute('INSERT INTO peer_certificates VALUES(?,?)', (identity.server_id,peer.runtime.certificate))
                conn.execute("INSERT INTO contacts VALUES(?,?,?,?,'accepted','')", (node.uid,identity.server_id,peer.uid,peer.device.model_dump_json()))
                conn.execute('INSERT INTO federation_contact_devices VALUES(?,?,?,?,?,1)', (node.uid,identity.server_id,peer.uid,peer.device.device_id,peer.device.model_dump_json()))
                conn.execute('INSERT INTO profiles VALUES(?,?,?,?)', (node.uid,identity.server_id,peer.uid,json.dumps({'display_name':peer.name})))
            node.service.transport.private_origins = {peer.runtime.origin:{'127.0.0.1'}}
            monkeypatch.setenv('FEDERATION_BIND_PORT',str(node.port))
            node.runtime.refresh()
        yield nodes
    finally:
        for node in nodes:
            node.runtime.stop()


def endpoint(peer):
    return f'/api/federation/chats/{peer.device.server_id}/{peer.uid}'


def deliver(sender,peer,message):
    ready=sender.client.post('/api/federation/prepare',json={'peer_id':peer.device.server_id,'device_id':sender.device.device_id,
                             'target_actor_id':peer.uid,'operation':'message_send','payload':message})
    if ready.status_code != 200:
        return ready
    intent=ready.json['intent'] | {'event_id':message['message_id']}
    proof=sender.keys.sign(sender.device,peer.device.server_id,intent,int(time.time()))
    return sender.client.post('/api/federation/send',json={'peer_id':peer.device.server_id,'intent':intent,'proof':proof})


def test_text_queue_retries_and_reads(peers,monkeypatch):
    sender,friend=peers
    payload={'message_id':uuid4().hex,'text':'Привет с другого сервера'}
    friend.runtime.stop()
    assert sender.client.post(endpoint(friend)+'/queue',json=payload).status_code==200
    assert deliver(sender,friend,payload).status_code==503
    assert sender.client.get(endpoint(friend)).json['items'][0]['delivered']==0
    monkeypatch.setenv('FEDERATION_BIND_PORT', str(friend.port))
    friend.runtime.refresh()
    assert deliver(sender,friend,payload).status_code==200
    assert deliver(sender,friend,payload).status_code==200
    incoming=friend.client.get(endpoint(sender)).json['items']
    assert len(incoming)==1 and incoming[0]['body']==payload['text'] and incoming[0]['incoming']==1
    assert sender.client.get(endpoint(friend)).json['items'][0]['delivered']==1
    assert friend.client.get('/api/federation/chats').json['items'][0]['unread']==1
    assert friend.client.post(endpoint(sender)+'/read',json={'through':incoming[0]['id']}).status_code==200
    assert friend.client.get('/api/federation/chats').json['items'][0]['unread']==0
    assert deliver(friend,sender,{'message_id':uuid4().hex,'text':'Вижу сообщение'}).status_code==200
    assert sender.client.get('/api/federation/chats').json['items'][0]['unread']==1


def test_revoke_and_disable_stop_messages(peers):
    sender,friend=peers
    with friend.runtime.state.transaction() as conn:
        conn.execute("UPDATE contacts SET status='blocked' WHERE user_id=?", (friend.uid,))
    payload={'message_id':uuid4().hex,'text':'This must stay on the local server'}
    assert deliver(sender,friend,payload).status_code==403
    assert friend.client.get(endpoint(sender)).status_code==403
    assert friend.client.get('/api/federation/chats').json['items']==[]
    with sender.db.connection() as conn:
        conn.execute('UPDATE users SET settings=? WHERE id=?', ('{"modules":{"chat":false}}',sender.uid))
    assert sender.client.post(endpoint(friend)+'/queue',json=payload).status_code==403
    assert sender.client.get('/api/federation/chats').json['items']==[]


@pytest.mark.parametrize('engine',['sqlite','postgres'])
def test_message_schema_can_be_added_without_changing_existing_content(databases, engine):
    from app.database import PRE_FEDERATED_MESSAGES_SCHEMA_HASH, SCHEMA_HASH, postgres_schema
    from app.federation.schema import FEDERATED_MESSAGES_SCHEMA

    db=databases(engine)
    uid=uuid4().hex
    with db.connection() as conn:
        conn.execute('INSERT INTO users(id,login,password,settings,created,role) VALUES(?,?,?,?,?,?)',
                     (uid,'existing-owner','test','{}',0,'owner'))
        conn.execute('INSERT INTO notes(id,user_id,title,body,created,updated) VALUES(?,?,?,?,?,?)',
                     ('a'*16,uid,'Existing shared note','Existing content',1,1))
    db.close_pool()
    raw=db._connect()
    sql_param='?' if engine=='sqlite' else '%s'
    try:
        # The previous release had no text-chat table or its indices.
        raw.execute('DROP TABLE federation_messages')
        raw.execute('UPDATE storage_metadata SET value='+sql_param+" WHERE key='schema'",(PRE_FEDERATED_MESSAGES_SCHEMA_HASH,))
        raw.commit()
        raw.execute('BEGIN IMMEDIATE' if engine=='sqlite' else 'SELECT pg_advisory_xact_lock(712941583)')
        metadata=dict(raw.execute('SELECT key,value FROM storage_metadata'))
        assert metadata['schema']==PRE_FEDERATED_MESSAGES_SCHEMA_HASH
        assert db._bind_root(raw,metadata,db._root_marker()) is None
        statements=(FEDERATED_MESSAGES_SCHEMA.split(';') if engine=='sqlite' else
                    [part for part in postgres_schema(db.cipher) if part.startswith(('CREATE TABLE IF NOT EXISTS federation_messages', 'CREATE INDEX IF NOT EXISTS federation_messages_'))])
        for statement in statements:
            if statement.strip():
                raw.execute(statement)
        raw.execute('UPDATE storage_metadata SET value='+sql_param+" WHERE key='schema'",(SCHEMA_HASH,))
        raw.commit()
    finally:
        raw.close()
    db.initialize(create=False)
    with db.connection() as conn:
        assert tuple(conn.execute('SELECT title,body FROM notes WHERE id=?',('a'*16,)).fetchone())==('Existing shared note','Existing content')
        assert conn.execute('SELECT COUNT(*) FROM federation_messages').fetchone()[0]==0
