"""Exact-address discovery and bilateral friendship on trusted TLS peers."""
from tests.test_federation_messages import deliver, endpoint, peers
from tests.test_federation_runtime import databases
from uuid import uuid4

DIRECTORY = '/api/federation/directory'


def test_same_login_on_two_servers_is_private_until_opt_in_and_connects_exactly(peers):
    alice,bob=peers
    for node in peers:
        with node.db.connection() as conn:
            conn.execute('DELETE FROM federation_contacts WHERE user_id=?',(node.uid,))
            conn.execute('UPDATE users SET login=?,settings=? WHERE id=?',
                         ('alex','{"profile":{"display_name":"Alex"}}',node.uid))
    assert alice.client.get(DIRECTORY+'/settings').json['enabled'] is False
    assert bob.client.get(DIRECTORY+'/settings').json['enabled'] is False

    def lookup(value):
        return alice.client.post(DIRECTORY+'/lookup',json={'address':value})

    assert lookup('@alex@alice.example').json == {'local':True,'login':'alex'}
    hidden = lookup('@alex@bob.example')
    missing = lookup('@another@bob.example')
    assert hidden.status_code == missing.status_code
    assert hidden.json == missing.json == {'error':'directory_person_unavailable'}
    assert lookup('@alex@unknown.example').json == {'error':'directory_server_unavailable'}
    assert bob.client.put(DIRECTORY+'/settings',json={'enabled':True}).status_code==200
    assert lookup(f'@alex@bob.example:{bob.port}').json == {'error':'directory_server_unavailable'}
    found = lookup('@Alex@BOB.example')
    assert found.status_code==200, found.json
    result = found.json
    assert result['peer_id']==bob.device.server_id
    assert result['person']=={'actor_id':bob.uid,'login':'alex','name':'Alex','address':'@alex@bob.example'}
    assert lookup('@al*@bob.example').status_code==403

    payload={'peer_id':result['peer_id'],'actor_id':result['person']['actor_id'],'device_id':alice.device.device_id}
    for _ in range(2):
        offer = alice.client.post(DIRECTORY+'/request',json=payload)
        assert offer.status_code==200,offer.json
    assert alice.client.get('/api/federation/chats').json['items']==[]
    items=bob.client.get(DIRECTORY+'/requests').json['items']
    assert len(items)==1 and items[0]['profile']['login']=='alex' and items[0]['site']=='https://alice.example'
    acceptance=DIRECTORY+'/requests/'+items[0]['from']+'/'+items[0]['id']+'/accept'
    response=bob.client.post(acceptance,json={'device_id':bob.device.device_id})
    assert response.status_code==200,response.json
    assert response.json['status']=='accepted'
    assert alice.client.get(DIRECTORY+'/card/'+bob.device.server_id+'/'+bob.uid).json['actor']['actor_id']==bob.uid
    assert bob.client.get(DIRECTORY+'/requests').json['items']==[]
    for node,friend in (peers,peers[::-1]):
        chat=node.client.get('/api/federation/chats').json['items']
        assert len(chat)==1 and chat[0]['actor_id']==friend.uid and chat[0]['last_message'] is None
    sent=deliver(alice,bob,{'message_id':uuid4().hex,'text':'Точный адрес с другого сервера'})
    assert sent.status_code==200,sent.json
    assert bob.client.get(endpoint(alice)).json['items'][0]['body']=='Точный адрес с другого сервера'

    with bob.db.connection() as conn:
        conn.execute('UPDATE users SET login=? WHERE id=?',('alex-renamed',bob.uid))
    assert lookup('@alex@bob.example').json == {'error':'directory_person_unavailable'}
    assert lookup('@alex-renamed@bob.example').json['person']['actor_id']==bob.uid
    assert alice.client.get('/api/federation/chats').json['items'][0]['actor_id']==bob.uid
    assert bob.client.put(DIRECTORY+'/settings',json={'enabled':False}).status_code==200
    assert lookup('@alex-renamed@bob.example').json == {'error':'directory_person_unavailable'}
    assert len(alice.client.get('/api/federation/chats').json['items'])==1


def test_directory_decline_never_creates_friendship_or_chat(peers):
    alice,bob=peers
    for node in peers:
        with node.db.connection() as conn:
            conn.execute('DELETE FROM federation_contacts WHERE user_id=?',(node.uid,))
    assert bob.client.put(DIRECTORY+'/settings',json={'enabled':True}).status_code==200
    payload={'peer_id':bob.device.server_id,'actor_id':bob.uid,'device_id':alice.device.device_id}
    assert alice.client.post(DIRECTORY+'/request',json=payload).status_code==200
    request=bob.client.get(DIRECTORY+'/requests').json['items'][0]
    entry=DIRECTORY+'/requests/'+request['from']+'/'+request['id']
    assert bob.client.post(entry+'/decline',json={}).status_code==200
    assert alice.client.post(DIRECTORY+'/request',json=payload).status_code==200
    assert bob.client.get(DIRECTORY+'/requests').json['items']==[]
    assert bob.client.post(entry+'/accept',json={'device_id':bob.device.device_id}).status_code!=200
    assert alice.client.get('/api/federation/chats').json['items']==[]
    assert bob.client.get('/api/federation/chats').json['items']==[]
