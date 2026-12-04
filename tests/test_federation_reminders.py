"""Reminder consent across independent databases and the real mTLS transport."""
import time
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from app.federation import reminders
from app.http import HTTPError
from app.modules.tasks import create_tasks_router
from tests.test_federation_messages import peers
from tests.test_federation_runtime import databases


def fail(status, message):
    raise HTTPError(status,message)


def install_tasks(nodes):
    for node in nodes:
        router = create_tasks_router(node.db.connection,lambda request, uid=node.uid:{'user_id':uid},
                                     lambda:int(time.time()),fail)
        node.runtime.main.app.include_router(router)


def api(node, method, path, body=None, *, status=200):
    client = node.runtime.main.app.test_client()
    result = client.open(path,method=method,**({'json':body} if body is not None else {}))
    assert result.status_code==status,(method,path,result.json)
    return result.json


def send(node, friend, task, identifier=None, *, status=200):
    return api(node,'POST',reminders.LOCAL,{'id':identifier or uuid4().hex,'task_id':task['id'],
                                          'task_version':task['version'],'actor_id':friend.uid,
                                          'peer_id':friend.device.server_id},status=status)


def outgoing(node, offer, action):
    path = f"{reminders.LOCAL}/outgoing/{offer['id']}/{action}"
    return api(node,'POST',path,{'revision':offer['revision']})


def incoming(node, offer, action, *, status=200):
    path = f"{reminders.LOCAL}/incoming/{offer['peer_id']}/{offer['actor_id']}/{offer['id']}/{action}"
    return api(node,'POST',path,{'revision':offer['revision']},status=status)


def sync(node, offer):
    name = reminders.key(node.uid,'out',offer['id'])
    with node.db.connection() as c:
        saved = reminders.read(c,name)
        reminders.store(c,name,saved | {'next_attempt':0})
    assert reminders.deliver(node.service)
    return next(row for row in api(node,'GET',reminders.LOCAL)['outgoing'] if row['id']==offer['id'])


def restart(node, monkeypatch):
    monkeypatch.setenv('FEDERATION_BIND_PORT',str(node.port))
    node.runtime.refresh()


def test_offline_delivery_explicit_update_and_independent_copy(peers, monkeypatch):
    sender, recipient = peers
    install_tasks(peers)
    reminder = api(sender,'POST','/api/tasks',{'title':'Старое название','notes':'Только выбранное напоминание',
                                             'day':'2030-07-14','time':'12:00','tags':['поездка']})
    api(sender,'POST','/api/tasks',{'title':'Личное напоминание отправителя'})
    local = api(recipient,'POST','/api/tasks',{'title':'Личное напоминание получателя'})
    recipient.runtime.stop()
    queued = send(sender,recipient,reminder)
    assert queued['delivery']=='queued'
    assert send(sender,recipient,reminder,queued['id'])['id']==queued['id']
    assert send(sender,recipient,reminder)['id']==queued['id']
    assert api(recipient,'GET',reminders.LOCAL)['incoming']==[]

    restart(recipient,monkeypatch)
    delivered = sync(sender,queued)
    assert delivered['delivery']=='sent'
    previous, = api(recipient,'GET',reminders.LOCAL)['incoming']
    assert previous['reminder']['title']=='Старое название'
    assert set(previous['reminder'])==reminders.FIELDS
    assert [task['id'] for task in api(recipient,'GET','/api/tasks')]==[local['id']]

    api(sender,'PATCH','/api/tasks/'+reminder['id'],{'title':'Уточнённая поездка'})
    assert api(recipient,'GET',reminders.LOCAL)['incoming'][0]['reminder']['title']=='Старое название'
    updated = outgoing(sender,delivered,'update')
    assert updated['revision']==2 and updated['delivery']=='sent'
    incoming(recipient,previous,'accept',status=409)
    offer, = api(recipient,'GET',reminders.LOCAL)['incoming']
    assert offer['reminder']['title']=='Уточнённая поездка'

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _:incoming(recipient,offer,'accept'),range(2)))
    assert all(result=={'status':'accepted','revision':2} for result in results)
    assert sync(sender,updated)['status']=='accepted'
    copied = [task for task in api(recipient,'GET','/api/tasks') if task['id']!=local['id']]
    assert len(copied)==1 and copied[0]['title']=='Уточнённая поездка' and copied[0]['time']=='12:00'
    assert copied[0]['parent_id'] is None and not copied[0]['done']

    api(recipient,'PATCH','/api/tasks/'+copied[0]['id'],{'title':'Своя поездка'})
    assert next(item for item in api(sender,'GET','/api/tasks') if item['id']==reminder['id'])['title']=='Уточнённая поездка'
    api(sender,'DELETE','/api/tasks/'+reminder['id'])
    assert any(task['title']=='Своя поездка' for task in api(recipient,'GET','/api/tasks'))


def test_decline_and_offline_cancellation_never_create_a_copy(peers, monkeypatch):
    sender, recipient = peers
    install_tasks(peers)
    task = api(sender,'POST','/api/tasks',{'title':'Два предложения'})
    sent = send(sender,recipient,task)
    offer, = api(recipient,'GET',reminders.LOCAL)['incoming']
    sender.runtime.stop()
    assert incoming(recipient,offer,'decline')['status']=='declined'
    restart(sender,monkeypatch)
    assert sync(sender,sent)['status']=='declined'
    assert api(recipient,'GET','/api/tasks')==[]

    recipient.runtime.stop()
    waiting = send(sender,recipient,task)
    with sender.db.connection() as c:
        initial = reminders.read(c,reminders.key(sender.uid,'out',waiting['id']))
    cancelled = outgoing(sender,waiting,'cancel')
    assert cancelled['action']=='cancel' and cancelled['delivery']=='queued'
    restart(recipient,monkeypatch)
    assert sync(sender,cancelled)['status']=='cancelled'
    peer = recipient.service.identity.descriptor
    assert reminders.post(sender.service,sender.uid,peer,initial,int(time.time()))['status']=='cancelled'
    assert api(recipient,'GET',reminders.LOCAL)['incoming']==[]
    assert api(recipient,'GET','/api/tasks')==[]


def test_accept_and_cancel_race_has_one_result_and_rechecks_friendship(peers):
    sender, recipient = peers
    install_tasks(peers)
    task = api(sender,'POST','/api/tasks',{'title':'Напоминание'})
    sent = send(sender,recipient,task)
    offer, = api(recipient,'GET',reminders.LOCAL)['incoming']
    path = f"{reminders.LOCAL}/incoming/{offer['peer_id']}/{offer['actor_id']}/{offer['id']}/accept"
    with ThreadPoolExecutor(max_workers=2) as executor:
        accepted = executor.submit(lambda:recipient.runtime.main.app.test_client().post(path,json={'revision':offer['revision']}))
        cancelled = executor.submit(outgoing,sender,sent,'cancel')
        acceptance, outcome = accepted.result(),cancelled.result()
    assert outcome['status'] in {'accepted','cancelled'}
    copies = api(recipient,'GET','/api/tasks')
    assert len(copies)==(1 if outcome['status']=='accepted' else 0)
    assert acceptance.status_code==(200 if copies else 503)

    send(sender,recipient,task)
    offer, = api(recipient,'GET',reminders.LOCAL)['incoming']
    with recipient.runtime.state.transaction() as c:
        c.execute("UPDATE contacts SET status='blocked' WHERE user_id=?",(recipient.uid,))
    assert api(recipient,'GET',reminders.LOCAL)['incoming']==[]
    incoming(recipient,offer,'accept',status=403)


def test_stale_preview_does_not_send_newer_content(peers):
    sender, recipient = peers
    install_tasks(peers)
    original = api(sender,'POST','/api/tasks',{'title':'Проверенное содержимое'})
    updated = api(sender,'PATCH','/api/tasks/'+original['id'],{'title':'Пока не просмотрено'})
    send(sender,recipient,original,status=409)
    assert api(recipient,'GET',reminders.LOCAL)['incoming']==[]

    send(sender,recipient,updated)
    offer, = api(recipient,'GET',reminders.LOCAL)['incoming']
    assert offer['reminder']['title']=='Пока не просмотрено'
