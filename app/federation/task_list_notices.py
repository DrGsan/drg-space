"""Deliver shared-list invitations to the recipient's normal inbox."""
import json
import time

from app.modules.preferences import module_enabled
from app.modules.tasks import ListPayload
from app.task_invitations import LIFETIME

from . import task_lists
from .identity import FederationError

OUTBOX = 'federation-list-notice-out:'
INBOX = 'federation-list-notice-in:'
KIND = 'federated_task_invitation'


def inbox_key(uid, peer_id, actor_id, invitation_id):
    return INBOX+':'.join((uid,peer_id,actor_id,invitation_id))


def pending_record(db, name):
    row = db.execute('SELECT value FROM app_settings WHERE key=?',(name,)).fetchone()
    return json.loads(row[0]) if row else None


def enqueue(db, grant, stamp, *, list_name=None):
    if grant['expires']<=stamp:
        return
    fields = ('owner_id','peer_id','actor_id','list_id','id','expires')
    job = {key:grant[key] for key in fields} | {'name':list_name,'attempts':0,'next':stamp}
    task_lists.store(db,OUTBOX+grant['owner_id']+':'+grant['id'],job)


def deliver(service, *, clock=time.time):
    if not service.identity:
        return False
    stamp = int(clock())
    with service.state.transaction() as connection:
        if not service.enabled(connection):
            return False
        db = connection.application_connection
        jobs = ((key,json.loads(value)) for key,value in
                db.execute('SELECT key,value FROM app_settings WHERE key LIKE ?',(OUTBOX+'%',)))
        due = min(((key,item) for key,item in jobs if item['next']<=stamp<item['expires']),
                  key=lambda pair:pair[1]['next'],default=None)
        if not due:
            return False
        name,job = due
        try:
            _,peer = task_lists.authorize(service,connection,job['owner_id'],job['peer_id'],job['actor_id'])
        except FederationError:
            db.execute('DELETE FROM app_settings WHERE key=?',(name,))
            return True
        list_name = job['name']
        if list_name is not None:
            grant = pending_record(db,task_lists.key(job['owner_id'],job['list_id'],job['peer_id'],job['actor_id']))
            if not grant or grant['id']!=job['id'] or grant['status']!='pending':
                db.execute('DELETE FROM app_settings WHERE key=?',(name,))
                return True
            try:
                row = task_lists.live_list(db,job['owner_id'],job['list_id'])
                list_name = json.loads(row['payload'])['name']
            except FederationError:
                list_name = None
        leased = job | {'next':stamp+60}
        task_lists.store(db,name,leased)
    try:
        response = service.transport.post(peer,task_lists.PATH,{
            'actor':job['owner_id'],'target':job['actor_id'],'action':'notice',
            'data':{'list_id':job['list_id'],'grant_id':job['id'],'expires':job['expires'],'list_name':list_name},
        },int(clock()))
    except FederationError:
        response = None
    with service.state.transaction() as connection:
        db = connection.application_connection
        if pending_record(db,name)==leased:
            if response=={'ok':True}:
                db.execute('DELETE FROM app_settings WHERE key=?',(name,))
            else:
                attempts = min(5,job['attempts']+1)
                task_lists.store(db,name,job | {'attempts':attempts,'next':int(clock())+min(300,10*2**attempts)})
    return True


def receive(db, uid, peer_id, actor_id, data, stamp):
    if set(data)!={'list_id','grant_id','expires','list_name'}:
        task_lists.fail(422)
    lid = task_lists.valid(data['list_id'],task_lists.TASK_ID)
    identifier = task_lists.valid(data['grant_id'])
    expires, title = data['expires'],data['list_name']
    if type(expires) is not int or not stamp<expires<=stamp+LIFETIME+300:
        task_lists.fail(422)
    if title is not None:
        title = ListPayload.model_validate({'name':title}).name
    name = inbox_key(uid,peer_id,actor_id,identifier)
    old = pending_record(db,name)
    if old and (old['list_id']!=lid or old['expires']!=expires):
        task_lists.fail(422)
    if title is None:
        if old:
            settle(db,uid,peer_id,actor_id,lid,identifier,'revoked')
        else:
            insert(db,name,{'list_id':lid,'expires':expires,'status':'revoked'},uid,peer_id,actor_id)
    elif not old:
        insert(db,name,{'list_id':lid,'expires':expires,'status':'pending'},uid,peer_id,actor_id)
        from app.notifications import notify
        notification = notify(db,uid,KIND,{'list_id':lid,'list_name':title,'invitation_id':identifier,
                                             'peer_id':peer_id,'sender_id':actor_id},stamp)
        task_lists.store(db,name,{'list_id':lid,'expires':expires,'status':'pending','notification':notification})
    return {'ok':True}


def insert(db, name, item, uid, peer_id, actor_id):
    if db.execute('SELECT COUNT(*) FROM app_settings WHERE key LIKE ?',
                  (INBOX+':'.join((uid,peer_id,actor_id)) + ':%',)).fetchone()[0]>=200:
        task_lists.fail(422)
    task_lists.store(db,name,item)


def settle(db, uid, peer_id, actor_id, lid, identifier, status, *, expires=None):
    name = inbox_key(uid,peer_id,actor_id,identifier)
    record = pending_record(db,name)
    if not record:
        stamp = int(time.time())
        if type(expires) is int and stamp<expires<=stamp+LIFETIME+300:
            insert(db,name,{'list_id':lid,'expires':expires,'status':status},uid,peer_id,actor_id)
        return
    if record['list_id']!=lid or record['status']=='revoked':
        return
    task_lists.store(db,name,record | {'status':status})
    if record.get('notification'):
        db.execute('UPDATE notifications SET read=1 WHERE id=? AND user_id=?',(record['notification'],uid))


def visible(db, uid, data, stamp, settings):
    if not module_enabled(settings,'tasks'):
        return None
    peer_id,actor_id,invitation_id = (data.get(key) for key in ('peer_id','sender_id','invitation_id'))
    if not all(isinstance(value,str) and task_lists.ID.fullmatch(value) for value in (peer_id,actor_id,invitation_id)):
        return None
    item = pending_record(db,inbox_key(uid,peer_id,actor_id,invitation_id))
    if not item or item['expires']<=stamp or item['status'] not in ('pending','accepted') or item['list_id']!=data.get('list_id'):
        return None
    active = db.execute("SELECT value FROM federation_metadata WHERE key='enabled'").fetchone()
    if not active or active[0]!='true':
        return None
    peer = db.execute("""SELECT p.descriptor FROM federation_peers p
        JOIN federation_contacts c ON c.peer_id=p.id
        WHERE c.user_id=? AND c.actor_id=? AND p.id=? AND p.active=1 AND c.status='accepted'""",
        (uid,actor_id,peer_id)).fetchone()
    return (item,json.loads(peer[0])['origin']) if peer else None


def purge(db, stamp):
    for key,value in db.execute('SELECT key,value FROM app_settings WHERE key LIKE ? OR key LIKE ?',
                                (INBOX+'%',OUTBOX+'%')).fetchall():
        if json.loads(value)['expires']<=stamp:
            db.execute('DELETE FROM app_settings WHERE key=?',(key,))


def clear(db):
    db.execute('DELETE FROM app_settings WHERE key LIKE ? OR key LIKE ?',(INBOX+'%',OUTBOX+'%'))
    db.execute('DELETE FROM notifications WHERE kind=?',(KIND,))
