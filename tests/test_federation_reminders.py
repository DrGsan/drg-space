"""A federated friend edits the same reminder list under a scoped live grant."""
import time

from app.federation import task_list_notices as notices, task_lists
from app.http import HTTPError
from app.modules.tasks import create_tasks_router
from app.notifications import create_notifications_router
from tests.test_federation_messages import peers
from tests.test_federation_runtime import databases


def fail(status, message):
    raise HTTPError(status,message)


def install_tasks(nodes):
    for node in nodes:
        actor = lambda request, uid=node.uid:{'user_id':uid}
        now = lambda:int(time.time())
        node.runtime.main.app.include_router(create_tasks_router(node.db.connection,actor,now,fail))
        node.runtime.main.app.include_router(create_notifications_router(
            node.db.connection,actor,None,lambda *args,**kwargs:None,None,now,fail,'https://'+node.name+'.example'))


def api(node, method, path, body=None, *, status=200):
    response = node.client.open(path,method=method,**({'json':body} if body is not None else {}))
    assert response.status_code==status,(method,path,response.json)
    return response.json


def relay(node, owner, action, data=None, *, status=200):
    return api(node,'POST',f'{task_lists.LOCAL}/peer/{owner.device.server_id}/{owner.uid}',
               {'action':action,'data':data or {}},status=status)


def invite(owner, friend, lid):
    return api(owner,'POST',f'{task_lists.LOCAL}/{lid}/members',
               {'peer_id':friend.device.server_id,'actor_id':friend.uid})


def revoke(owner, friend, lid):
    return api(owner,'DELETE',f'{task_lists.LOCAL}/{lid}/members/{friend.device.server_id}/{friend.uid}')


def test_one_live_list_with_invitations_and_existing_edit_rules(peers):
    owner, friend = peers
    install_tasks(peers)
    shared = api(owner,'POST','/api/task-lists',{'name':'Поездка'})
    local = api(owner,'POST','/api/tasks',{'title':'Личные данные'})
    reminder = api(owner,'POST','/api/tasks',{'title':'Собрать вещи','list_id':shared['id']})
    api(owner,'POST','/api/federation/reminders',{},status=404)
    invite(owner,friend,shared['id'])
    invite(owner,friend,shared['id'])
    pending, = relay(friend,owner,'catalog')['items']
    assert pending['status']=='pending' and pending['list']['name']=='Поездка'
    assert relay(friend,owner,'tasks',{'after':''})['items']==[]
    grant={'list_id':shared['id'],'grant_id':pending['id']}
    relay(friend,owner,'update',grant|{'task_id':reminder['id'],'task':{'title':'Скрыто','version':1}},status=404)
    relay(friend,owner,'accept',grant)
    relay(friend,owner,'accept',grant)
    remote, = relay(friend,owner,'tasks',{'after':''})['items']
    assert remote['id']==reminder['id']
    assert api(friend,'GET','/api/tasks')==[]
    new=relay(friend,owner,'create',grant|{'task':{'title':'Ребёнок','parent_id':remote['id']}})
    changed=relay(friend,owner,'update',grant|{'task_id':remote['id'],'task':{'title':'Взять вещи','done':True,'version':remote['version']}})
    assert changed['title']=='Взять вещи' and changed['done']
    own = {item['id']:item for item in api(owner,'GET','/api/tasks')}
    assert own[new['id']]['done'] and own[remote['id']]['title']=='Взять вещи'
    relay(friend,owner,'update',grant|{'task_id':local['id'],'task':{'title':'Чужая запись','version':local['version']}},status=404)
    relay(friend,owner,'update',grant|{'task_id':remote['id'],'task':{'list_id':local['list_id'],'version':changed['version']}},status=404)
    relay(friend,owner,'update',grant|{'task_id':remote['id'],'task':{'title':'Старое','version':remote['version']}},status=409)
    with owner.db.connection() as conn:
        revision=task_lists.task_order.revision(conn,shared['id'])
    relay(friend,owner,'move',grant|{'task_id':new['id'],'task':{'revision':revision,'parent_id':None,'before_id':remote['id']}})
    relay(friend,owner,'delete',grant|{'task_id':new['id']})
    assert len(relay(friend,owner,'tasks',{'after':''})['items'])==1

    revoke(owner,friend,shared['id'])
    assert relay(friend,owner,'catalog')['items']==[]
    assert relay(friend,owner,'tasks',{'after':''})['items']==[]
    relay(friend,owner,'delete',grant|{'task_id':remote['id']},status=404)
    assert any(item['id']==remote['id'] for item in api(owner,'GET','/api/tasks'))


def test_reinvite_requires_a_fresh_grant_and_current_friendship(peers):
    owner, friend = peers
    install_tasks(peers)
    shared=api(owner,'POST','/api/task-lists',{'name':'Список'})
    invite(owner,friend,shared['id'])
    entry,=relay(friend,owner,'catalog')['items']
    old={'list_id':shared['id'],'grant_id':entry['id']}
    relay(friend,owner,'decline',old)
    assert relay(friend,owner,'catalog')['items']==[]
    invite(owner,friend,shared['id'])
    fresh,=relay(friend,owner,'catalog')['items']
    relay(friend,owner,'accept',old,status=404)
    relay(friend,owner,'accept',old|{'grant_id':fresh['id']})
    with owner.runtime.state.transaction() as conn:
        conn.execute("UPDATE contacts SET status='blocked' WHERE user_id=?",(owner.uid,))
    relay(friend,owner,'tasks',{'after':''},status=403)


def ready_jobs(node):
    with node.db.connection() as conn:
        rows=conn.execute('SELECT key,value FROM app_settings WHERE key LIKE ?',(notices.OUTBOX+'%',)).fetchall()
        for row in rows:
            job=notices.pending_record(conn,row['key'])
            task_lists.store(conn,row['key'],job | {'next':0})


def notifications(node):
    return api(node,'GET','/api/notifications')


def test_inbox_invitation_retries_and_accepts_without_duplicate(peers,monkeypatch):
    owner,friend=peers
    install_tasks(peers)
    shared=api(owner,'POST','/api/task-lists',{'name':'Список для друга'})
    reminder=api(owner,'POST','/api/tasks',{'title':'Проверить время','list_id':shared['id']})
    friend.runtime.stop()
    invite(owner,friend,shared['id'])
    assert notices.deliver(owner.service)
    assert notifications(friend)['unread']==0

    monkeypatch.setenv('FEDERATION_BIND_PORT',str(friend.port))
    friend.runtime.refresh()
    ready_jobs(owner)
    assert notices.deliver(owner.service)
    invite(owner,friend,shared['id'])
    assert not notices.deliver(owner.service)
    inbox=notifications(friend)
    assert inbox['unread']==1
    item,=inbox['items']
    payload=item['payload']
    assert item['kind']==notices.KIND and payload['list_name']==shared['name'] and payload['pending']
    assert 'Проверить время' not in str(item)
    assert payload['peer_id']==owner.device.server_id and payload['sender_id']==owner.uid
    assert relay(friend,owner,'tasks',{'after':''})['items']==[]
    grant={'list_id':payload['list_id'],'grant_id':payload['invitation_id']}
    relay(friend,owner,'accept',grant)
    relay(friend,owner,'accept',grant)
    inbox=notifications(friend)
    assert inbox['unread']==0
    assert inbox['list_invitations']=={str(item['id']):{'read':True,'pending':False}}
    assert relay(friend,owner,'tasks',{'after':''})['items'][0]['id']==reminder['id']


def test_revoking_pending_notice_and_declining_remove_actions(peers):
    owner,friend=peers
    install_tasks(peers)
    shared=api(owner,'POST','/api/task-lists',{'name':'Совместное'})
    invite(owner,friend,shared['id'])
    assert notices.deliver(owner.service)
    item,=notifications(friend)['items']
    payload=item['payload']
    grant={'list_id':payload['list_id'],'grant_id':payload['invitation_id']}
    revoke(owner,friend,shared['id'])
    assert notices.deliver(owner.service)
    assert notifications(friend)['list_invitations']=={}
    relay(friend,owner,'accept',grant,status=404)

    peer=friend.service.identity.descriptor
    owner.service.transport.post(peer,task_lists.PATH,{
        'actor':owner.uid,'target':friend.uid,'action':'notice',
        'data':grant|{'expires':item['expires'],'list_name':shared['name']},
    },int(time.time()))
    assert notifications(friend)['items']==[]
    invite(owner,friend,shared['id'])
    assert notices.deliver(owner.service)
    replacement,=notifications(friend)['items']
    assert replacement['payload']['invitation_id']!=grant['grant_id']
    relay(friend,owner,'decline',grant|{'grant_id':replacement['payload']['invitation_id']})
    assert notifications(friend)['items']==[]
    assert relay(friend,owner,'catalog')['items']==[]
