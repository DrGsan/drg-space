"""Share a live reminder list with an accepted friend on another server."""
import json
import re
import secrets
import time

from flask import request

from app import task_order
from app.account_lifecycle import pending
from app.http import HTTPError, Request
from app.modules import tasks
from app.modules.preferences import module_enabled
from app.task_invitations import LIFETIME, pending as local_invitations
from app.task_list_deletion import pending as deleting_list

from . import chat_preferences
from .identity import FederationError

PATH = '/_drg/federation/v1/task-lists'
LOCAL = '/api/federation/task-lists'
PREFIX = 'federation-task-list:'
ID = re.compile('[a-f0-9]{32}')
TASK_ID = re.compile(tasks.ID)
PAGE = 100


def fail(status, _message=None):
    error = FederationError({404:'federation_list_unavailable',409:'federation_list_changed',
                             422:'federation_list_invalid'}.get(status,'federation_list_denied'))
    error.status_code = status
    raise error


def valid(value, pattern=ID):
    if not isinstance(value,str) or not pattern.fullmatch(value):
        fail(422)
    return value


def account(db, uid):
    row = db.execute('SELECT settings FROM users WHERE id=?',(uid,)).fetchone()
    if not row or pending(db,uid) or not module_enabled(json.loads(row[0]),'tasks'):
        fail(404)


def authorize(service, connection, uid, peer_id, actor_id):
    db = connection.application_connection
    account(db,uid)
    peer = service.peer(connection,peer_id)
    service.contact(connection,uid,peer_id,actor_id,accepted=True)
    return db,peer


def key(uid, lid, peer, actor):
    return PREFIX+':'.join((uid,lid,peer,actor))


def grants(db, uid, stamp):
    return [item for name,value in db.execute('SELECT key,value FROM app_settings WHERE key LIKE ?',(PREFIX+uid+':%',))
            if (item:=json.loads(value))['status']=='active' or item['expires']>stamp]


def store(db, name, item):
    db.execute('INSERT INTO app_settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
               (name,json.dumps(item)))


def live_list(db, uid, lid):
    row = db.execute('SELECT * FROM task_lists WHERE id=? AND owner_id=?',(lid,uid)).fetchone()
    if not row or deleting_list(db,lid):
        fail(404)
    return dict(row)


def participants(db, uid, lid, stamp):
    active = db.execute('SELECT COUNT(*) FROM task_list_members WHERE list_id=?',(lid,)).fetchone()[0]
    return active + len(local_invitations(db,lid,stamp)) + sum(item['list_id']==lid for item in grants(db,uid,stamp))


def person(db, uid, peer, actor, origin):
    row = db.execute('SELECT profile FROM federation_profiles WHERE user_id=? AND peer_id=? AND actor_id=?',
                     (uid,peer,actor)).fetchone()
    profile = json.loads(row[0]) if row else {}
    nickname = chat_preferences.read(db,uid,peer,actor)['nickname']
    return {'id':peer+':'+actor, 'peer_id':peer, 'actor_id':actor, 'origin':origin,
            'display_name':nickname or profile.get('display_name') or profile.get('login') or actor,
            'login':profile.get('login') or ''}


def public(db, row, grant, stamp):
    details = tasks.ListPayload.model_validate(json.loads(row['payload'])).model_dump()
    members = []
    if grant['status']=='active':
        members = [{key:member[key] for key in ('id','display_name','login','owner') if key in member}
                   for member in tasks.serialize_list(db,row,row['owner_id'],stamp)['members'] if member['active']]
    return {'id':grant['id'],'status':grant['status'],'list':details | {'id':row['id'],'members':members}}


def task_page(db, uid, active, after):
    if not active:
        return {'items':[],'next':None}
    holders = ','.join('?' for _ in active)
    rows = db.execute('SELECT t.*,d.list_id,d.parent_id,d.payload,d.completed_at,d.version FROM task_details d '
                      'JOIN tasks t ON t.id=d.task_id WHERE t.user_id=? AND d.list_id IN ('+holders+') '
                      'AND t.id>? ORDER BY t.id LIMIT ?', (uid,*active,after,PAGE+1)).fetchall()
    positions = {lid:task_order.positions(db,lid) for lid in {row['list_id'] for row in rows}}
    return {'items':[tasks.serialize_task(row,positions[row['list_id']].get(row['id'],0)) for row in rows[:PAGE]],
            'next':rows[PAGE-1]['id'] if len(rows)>PAGE else None}


def execute(db, uid, peer, actor, action, data, stamp):
    selected = {}
    for grant in grants(db,uid,stamp):
        if (grant['peer_id'],grant['actor_id'])!=(peer,actor):
            continue
        try:
            row = live_list(db,uid,grant['list_id'])
        except FederationError:
            continue
        selected[row['id']] = (row,grant)
    if action=='catalog' and not data:
        return {'items':[public(db,row,grant,stamp) for row,grant in selected.values()]}
    if action=='tasks' and set(data)=={'after'}:
        after = valid(data['after'],TASK_ID) if data['after']!='' else ''
        active = [lid for lid,(_,grant) in selected.items() if grant['status']=='active']
        tasks._prepare(db,uid,stamp)
        return task_page(db,uid,active,after)
    lid = valid(data.get('list_id'),TASK_ID)
    if lid not in selected:
        fail(404)
    row,grant = selected[lid]
    if grant['id']!=valid(data.get('grant_id')):
        fail(404)
    fields = {'list_id','grant_id'}
    if action in ('accept','decline') and set(data)==fields:
        if action=='decline':
            if grant['status']!='pending':
                fail(404)
            db.execute('DELETE FROM app_settings WHERE key=?',(key(uid,lid,peer,actor),))
        elif grant['status']=='pending':
            store(db,key(uid,lid,peer,actor),grant | {'status':'active'})
        return {'ok':True,'expires':grant['expires']}
    if grant['status']!='active':
        fail(404)
    tasks._prepare(db,uid,stamp)
    now = lambda: stamp
    if action=='create' and set(data)==fields|{'task'}:
        task = tasks.Task.model_validate(data['task'] | {'list_id':lid})
        return tasks.create_list_task(db,row,task,now,fail)
    if action not in ('update','move','delete') or set(data)!=fields|{'task_id'}|({'task'} if action!='delete' else set()):
        fail(422)
    task = tasks._task_row(db,valid(data['task_id'],TASK_ID))
    if not task or task['user_id']!=uid or task['list_id']!=lid:
        fail(404)
    if action=='delete':
        return tasks.delete_list_task(db,task)
    if action=='move':
        return tasks.move_list_task(db,task,tasks.TaskMove.model_validate(data['task']),fail)

    def scoped_access(target):
        if target!=lid:
            fail(404)
        return row
    change = tasks.TaskUpdate.model_validate(data['task'])
    if change.version is None:
        fail(409)
    return tasks.update_list_task(db,task,change,scoped_access,lid,now,fail)


def purge(db, stamp):
    for name,value in db.execute('SELECT key,value FROM app_settings WHERE key LIKE ?',(PREFIX+'%',)).fetchall():
        item = json.loads(value)
        row = db.execute('SELECT owner_id FROM task_lists WHERE id=?',(item['list_id'],)).fetchone()
        if not row or row[0]!=item['owner_id'] or item['status']=='pending' and item['expires']<=stamp:
            db.execute('DELETE FROM app_settings WHERE key=?',(name,))


def install(service):
    router = service.router

    @router.get(LOCAL)
    def index():
        uid = service.local_user()
        with service.state.transaction() as connection:
            db = connection.application_connection
            account(db,uid)
            if not service.identity or not service.enabled(connection):
                return {'friends':[],'managed':[]}
            friends = []
            for record in connection.execute("SELECT peer_id,actor_id FROM contacts WHERE user_id=? AND status='accepted'",(uid,)):
                try:
                    peer = service.peer(connection,record['peer_id'])
                except FederationError:
                    continue
                friends.append(person(db,uid,peer.server_id,record['actor_id'],peer.origin))
            contacts = {(friend['peer_id'],friend['actor_id']):friend for friend in friends}
            managed = [item | {'person':contacts[(item['peer_id'],item['actor_id'])]} for item in grants(db,uid,int(time.time()))
                       if (item['peer_id'],item['actor_id']) in contacts]
            return {'friends':friends,'managed':managed}

    @router.post(LOCAL+'/<lid>/members')
    def invite(lid):
        from .task_list_notices import enqueue
        uid = service.local_user()
        data,_ = service.body()
        service.fields(data,('peer_id','actor_id'))
        peer,actor = valid(data['peer_id']),valid(data['actor_id'])
        lid = valid(lid,TASK_ID)
        stamp = int(time.time())
        with service.state.transaction() as connection:
            db,_ = authorize(service,connection,uid,peer,actor)
            row = live_list(db,uid,lid)
            name = key(uid,lid,peer,actor)
            existing = next((item for item in grants(db,uid,stamp) if
                             (item['list_id'],item['peer_id'],item['actor_id'])==(lid,peer,actor)),None)
            if not existing:
                if participants(db,uid,lid,stamp)>=49:
                    fail(422)
                grant = {'id':secrets.token_hex(16),'owner_id':uid,'peer_id':peer,'actor_id':actor,
                         'list_id':lid,'status':'pending','expires':stamp+LIFETIME}
                store(db,name,grant)
                enqueue(db,grant,stamp,list_name=json.loads(row['payload'])['name'])
            return {'ok':True}

    @router.delete(LOCAL+'/<lid>/members/<peer>/<actor>')
    def revoke(lid,peer,actor):
        from .task_list_notices import enqueue,pending_record
        uid = service.local_user()
        with service.state.transaction() as connection:
            db = connection.application_connection
            live_list(db,uid,valid(lid,TASK_ID))
            name = key(uid,lid,valid(peer),valid(actor))
            grant = pending_record(db,name)
            if grant:
                enqueue(db,grant,int(time.time()))
                db.execute('DELETE FROM app_settings WHERE key=?',(name,))
        return {'ok':True}

    @router.post(LOCAL+'/peer/<peer>/<actor>')
    def relay(peer,actor):
        from .task_list_notices import settle
        uid = service.local_user()
        data,_ = service.body()
        service.fields(data,('action','data'))
        valid(peer);valid(actor)
        action,arguments = data['action'],data['data']
        if action not in ('catalog','tasks','accept','decline','create','update','move','delete') or not isinstance(arguments,dict):
            fail(422)
        decision = action in ('accept','decline')
        if decision:
            service.fields(arguments,('list_id','grant_id'))
            lid,grant_id = valid(arguments['list_id'],TASK_ID),valid(arguments['grant_id'])
        with service.state.transaction() as connection:
            _,descriptor = authorize(service,connection,uid,peer,actor)
        try:
            result = service.transport.post(descriptor,PATH,data|{'actor':uid,'target':actor},int(time.time()))
        except FederationError as error:
            status = getattr(error,'status_code',503)
            if decision and status in (403,404):
                with service.state.transaction() as connection:
                    settle(connection.application_connection,uid,peer,actor,lid,grant_id,'revoked')
            if status in (403,404,409,422):
                fail(status)
            raise
        with service.state.transaction() as connection:
            db,_ = authorize(service,connection,uid,peer,actor)
            if decision:
                if not isinstance(result,dict) or result.get('ok') is not True:
                    raise FederationError('peer_result_unavailable')
                settle(db,uid,peer,actor,lid,grant_id,'accepted' if action=='accept' else 'declined',
                       expires=result.get('expires'))
        return result

    @router.post(PATH)
    def incoming():
        data,raw = service.body()
        peer,verified = service.incoming(raw)
        service.fields(data,('actor','target','action','data'))
        uid,actor = valid(data['target']),valid(data['actor'])
        action,arguments = data['action'],data['data']
        if not isinstance(action,str) or not isinstance(arguments,dict) or 'task' in arguments and not isinstance(arguments['task'],dict):
            fail(422)
        service.m.protection.rate(Request(request),'federated-task-list-peer',900,subject=peer.server_id)
        with service.state.transaction() as connection:
            db,_ = authorize(service,connection,uid,peer.server_id,actor)
            try:
                stamp = int(time.time())
                if action=='notice':
                    from .task_list_notices import receive
                    result = receive(db,uid,peer.server_id,actor,arguments,stamp)
                else:
                    result = execute(db,uid,peer.server_id,actor,action,arguments,stamp)
            except HTTPError as error:
                fail(error.status_code)
        return service.signed_result(peer,verified,result)
