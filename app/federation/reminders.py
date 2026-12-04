"""Send one reminder as a revocable offer, then create an independent copy."""
import hashlib
import json
import re
import time

from flask import request

from app.account_lifecycle import pending
from app.http import Request
from app.modules import tasks
from app.modules.preferences import module_enabled

from .identity import FederationError

PATH = '/_drg/federation/v1/reminders'
LOCAL = '/api/federation/reminders'
PREFIX = 'federation-reminder:'
LIFETIME = 7 * 86400
MAX_OUTGOING = 40
MAX_INCOMING = 120
TERMINAL = frozenset({'accepted', 'declined', 'cancelled'})
IDS = re.compile('[a-f0-9]{32}')
FIELDS = frozenset({'title', 'day', *tasks.TaskPayload.model_fields})


def identity(value):
    if not isinstance(value, str) or not IDS.fullmatch(value):
        raise FederationError('invalid_fields')
    return value


def changed():
    error = FederationError('reminder_offer_changed')
    error.status_code = 409
    return error


def key(uid, direction, *parts):
    return ':'.join((PREFIX+uid, direction, *parts))


def read(db, name):
    row = db.execute('SELECT value FROM app_settings WHERE key=?', (name,)).fetchone()
    return json.loads(row[0]) if row else None


def store(db, name, value):
    db.execute('INSERT INTO app_settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
               (name, json.dumps(value, ensure_ascii=False)))


def rows(db, pattern):
    return [(row['key'], json.loads(row['value']))
            for row in db.execute('SELECT key,value FROM app_settings WHERE key LIKE ?', (pattern,)).fetchall()]


def purge(db, stamp):
    for name, value in rows(db, PREFIX+'%'):
        if value['expires'] <= stamp:
            db.execute('DELETE FROM app_settings WHERE key=?', (name,))


def clear_pending(db):
    # Keep terminal receipts so that a restored copy cannot be accepted again
    # even if the user deleted that copy before taking the backup.
    for name, value in rows(db, PREFIX+'%'):
        if ':out:' in name or value['status'] not in TERMINAL:
            db.execute('DELETE FROM app_settings WHERE key=?', (name,))


def authorize(service, connection, uid, peer_id, actor_id):
    db = connection.application_connection
    owner = db.execute('SELECT settings FROM users WHERE id=?', (uid,)).fetchone()
    if not owner or pending(db, uid) or not module_enabled(json.loads(owner[0]), 'tasks'):
        raise FederationError('resource_access_denied')
    peer = service.peer(connection, peer_id)
    service.contact(connection, uid, peer_id, actor_id, accepted=True)
    return db, peer


def snapshot(value):
    if not isinstance(value, dict) or set(value) != FIELDS:
        raise FederationError('invalid_fields')
    return tasks.Task.model_validate(value).model_dump(include=FIELDS)


def task_snapshot(db, uid, task_id, stamp, *, version=None):
    if not isinstance(task_id, str) or not re.fullmatch(tasks.ID, task_id):
        raise FederationError('invalid_fields')
    from app.task_list_deletion import pending as list_pending
    settings = tasks._owner_settings(db, uid)
    tasks.ensure_task_details(db, uid, settings, stamp)
    row = tasks._task_row(db, task_id)
    if not row or row['user_id'] != uid or list_pending(db, row['list_id']):
        raise FederationError('resource_access_denied')
    if version is not None and row['version']!=version:
        raise changed()
    return snapshot({field: value for field, value in tasks.serialize_task(row).items() if field in FIELDS})


def public(db, uid, item):
    profile = db.execute('SELECT profile FROM federation_profiles WHERE user_id=? AND peer_id=? AND actor_id=?',
                         (uid,item['peer_id'],item['actor_id'])).fetchone()
    person = json.loads(profile[0]) if profile else {}
    name = person.get('display_name') or person.get('login') or item['actor_id']
    return {field: item[field] for field in ('id','peer_id','actor_id','title','status','revision','expires','reminder',
                                            'delivery','action','task_id') if field in item} | {'name': name}


def receipt(item):
    return {'status': item['status'], 'revision': item['revision']} if item else {'status': 'missing', 'revision': 0}


def copy_id(uid, item):
    binding = ':'.join((uid,item['peer_id'],item['actor_id'],item['id']))
    return hashlib.sha256(('drg-federated-reminder:'+binding).encode()).hexdigest()[:32]


def receive(db, uid, peer_id, data, stamp):
    identifier = identity(data['id'])
    actor_id = identity(data['actor'])
    name = key(uid,'in',peer_id,actor_id,identifier)
    action, revision, expires = data['action'], data['revision'], data['expires']
    if action not in ('offer','cancel','status') or type(revision) is not int or not 1 <= revision <= 1000:
        raise FederationError('invalid_fields')
    if type(expires) is not int or not stamp < expires <= stamp+LIFETIME+300:
        raise FederationError('reminder_offer_unavailable')
    content = snapshot(data['reminder']) if action=='offer' else None
    old = read(db,name)
    if old and old['expires']!=expires:
        raise FederationError('invalid_fields')
    if old and old['status'] in TERMINAL:
        return receipt(old)
    item = {'id':identifier, 'peer_id':peer_id, 'actor_id':actor_id, 'expires':expires, 'revision':revision}
    if not old and db.execute('SELECT 1 FROM tasks WHERE id=? AND user_id=?',(copy_id(uid,item),uid)).fetchone():
        return receipt(item | {'status':'accepted'})
    if action=='status' or old and revision < old['revision']:
        return receipt(old)
    if old and revision==old['revision']:
        if action!='offer' or old['reminder']!=content:
            raise FederationError('invalid_fields')
        return receipt(old)
    if not old and sum(entry['expires']>stamp for _,entry in rows(db,key(uid,'in','%'))) >= MAX_INCOMING:
        raise FederationError('reminder_offer_limit')
    if action=='cancel':
        item['status']='cancelled'
    else:
        item |= {'status':'pending','reminder':content}
    store(db,name,item)
    return receipt(item)


def post(service, uid, peer, item, stamp):
    action = 'status' if item['delivery']=='sent' else item['action']
    payload = {'id':item['id'],'actor':uid,'target':item['actor_id'],'action':action,
               'expires':item['expires'],'revision':item['revision']}
    if action=='offer':
        payload['reminder']=item['reminder']
    return service.transport.post(peer,PATH,payload,stamp)


def deliver(service, name=None, *, clock=time.time):
    """Lease one due record. Do not hold the database lock across the network."""
    if not service.identity:
        return False
    stamp = int(clock())
    with service.state.transaction() as connection:
        if not service.identity or not service.enabled(connection):
            return False
        db = connection.application_connection
        if name:
            item = read(db,name)
        else:
            due = [(stored,value) for stored,value in rows(db,PREFIX+'%:out:%')
                   if value['status']=='pending' and value['next_attempt']<=stamp<value['expires']]
            if not due:
                return False
            name,item = min(due,key=lambda pair: pair[1]['next_attempt'])
        if not item or item['status']!='pending' or not item['next_attempt']<=stamp<item['expires']:
            return False
        uid = name[len(PREFIX):].split(':',1)[0]
        try:
            _,peer = authorize(service,connection,uid,item['peer_id'],item['actor_id'])
        except FederationError:
            item.pop('reminder',None)
            store(db,name,item | {'status':'unavailable', 'delivery':'unavailable'})
            return True
        store(db,name,item | {'next_attempt':stamp+60})

    try:
        response = post(service,uid,peer,item,int(clock()))
        if (not isinstance(response,dict) or set(response)!={'status','revision'}
                or response['status'] not in ('pending','missing',*TERMINAL)
                or type(response['revision']) is not int or not 0<=response['revision']<=1000):
            raise FederationError('invalid_fields')
        delivery = 'sent'
    except FederationError as error:
        response = None
        delivery = 'unavailable' if getattr(error,'status_code',503) in (403,404) else 'queued'

    stamp = int(clock())
    with service.state.transaction() as connection:
        db = connection.application_connection
        latest = read(db,name)
        if not latest or latest['revision']!=item['revision'] or latest['status']!='pending':
            return True
        attempts = 0 if response else min(5,item['attempts']+1)
        if response and response['status'] in TERMINAL:
            latest.pop('reminder',None)
            latest['status']=response['status']
        elif response and (response['status']=='missing' or response['revision']!=item['revision'] or item['action']=='cancel'):
            delivery='queued'
        delay = 120 if delivery=='sent' else 300 if delivery=='unavailable' else min(300,10*2**attempts)
        store(db,name,latest | {'delivery':delivery,'attempts':attempts,'next_attempt':stamp+delay})
    return True


def install(service):
    router = service.router

    @router.get(LOCAL)
    def list_offers():
        uid = service.local_user()
        stamp = int(time.time())
        with service.state.transaction() as connection:
            if not service.identity or not service.enabled(connection):
                return {'incoming':[],'outgoing':[]}
            db = connection.application_connection
            result = {}
            for direction,label in (('in','incoming'),('out','outgoing')):
                items = []
                for _,item in rows(db,key(uid,direction,'%')):
                    if item['expires']<=stamp or direction=='in' and item['status']!='pending':
                        continue
                    try:
                        authorize(service,connection,uid,item['peer_id'],item['actor_id'])
                    except FederationError:
                        if direction=='in':
                            continue
                        item = item | {'status':'unavailable', 'delivery':'unavailable'} if item['status']=='pending' else item
                    items.append(public(db,uid,item))
                result[label]=sorted(items,key=lambda item:item['expires'],reverse=True)
            return result

    @router.post(LOCAL)
    def send():
        uid = service.local_user()
        data,_ = service.body()
        service.fields(data,('id','task_id','task_version','peer_id','actor_id'))
        if type(data['task_version']) is not int or data['task_version']<1:
            raise FederationError('invalid_fields')
        identifier,peer_id,actor_id = (identity(data[field]) for field in ('id','peer_id','actor_id'))
        stamp = int(time.time())
        name = key(uid,'out',identifier)
        with service.state.transaction() as connection:
            db,_ = authorize(service,connection,uid,peer_id,actor_id)
            existing = read(db,name)
            if existing and existing['expires']<=stamp:
                raise FederationError('reminder_offer_unavailable')
            if existing and (existing['peer_id'],existing['actor_id'],existing['task_id'])!=(peer_id,actor_id,data['task_id']):
                raise FederationError('invalid_fields')
            if not existing:
                active = [item for _,item in rows(db,key(uid,'out','%')) if item['expires']>stamp]
                same = next((item for item in active if item['status']=='pending' and
                             (item['peer_id'],item['actor_id'],item['task_id'])==(peer_id,actor_id,data['task_id'])),None)
                if same:
                    name = key(uid,'out',same['id'])
                else:
                    if len(active)>=MAX_OUTGOING:
                        raise FederationError('reminder_offer_limit')
                    content = task_snapshot(db,uid,data['task_id'],stamp,version=data['task_version'])
                    store(db,name,dict(id=identifier,peer_id=peer_id,actor_id=actor_id,task_id=data['task_id'],
                                       title=content['title'],reminder=content,status='pending',action='offer',revision=1,
                                       delivery='queued',attempts=0,next_attempt=stamp,expires=stamp+LIFETIME))
        deliver(service,name)
        with service.state.transaction() as connection:
            db,_ = authorize(service,connection,uid,peer_id,actor_id)
            return public(db,uid,read(db,name))

    @router.post(LOCAL+'/outgoing/<identifier>/<decision>')
    def outgoing(identifier,decision):
        uid = service.local_user()
        data,_ = service.body()
        service.fields(data,('revision',))
        if decision not in ('update','cancel','retry'):
            raise FederationError('invalid_fields')
        name = key(uid,'out',identity(identifier))
        stamp = int(time.time())
        with service.state.transaction() as connection:
            db = connection.application_connection
            item = read(db,name)
            if not item or item['status']!='pending' or item['expires']<=stamp:
                raise FederationError('reminder_offer_unavailable')
            authorize(service,connection,uid,item['peer_id'],item['actor_id'])
            if type(data['revision']) is not int or item['revision']!=data['revision']:
                raise changed()
            if decision!='retry':
                if item['revision']>=1000 or item['action']=='cancel':
                    raise FederationError('reminder_offer_unavailable')
                item['revision']+=1
                if decision=='cancel':
                    item.pop('reminder',None)
                    item['action']='cancel'
                else:
                    item['reminder']=task_snapshot(db,uid,item['task_id'],stamp)
                    item['title']=item['reminder']['title']
                item['delivery']='queued'
            store(db,name,item | {'next_attempt':stamp,'attempts':0})
        deliver(service,name)
        with service.state.transaction() as connection:
            db,_ = authorize(service,connection,uid,item['peer_id'],item['actor_id'])
            return public(db,uid,read(db,name))

    @router.post(LOCAL+'/incoming/<peer_id>/<actor_id>/<identifier>/<decision>')
    def decide(peer_id,actor_id,identifier,decision):
        uid = service.local_user()
        data,_ = service.body()
        service.fields(data,('revision',))
        if decision not in ('accept','decline'):
            raise FederationError('invalid_fields')
        name = key(uid,'in',identity(peer_id),identity(actor_id),identity(identifier))
        stamp = int(time.time())
        with service.state.transaction() as connection:
            db,_ = authorize(service,connection,uid,peer_id,actor_id)
            item = read(db,name)
            if not item or item['expires']<=stamp or item['status']=='cancelled':
                raise FederationError('reminder_offer_unavailable')
            if item['status'] in TERMINAL:
                return receipt(item)
            if type(data['revision']) is not int or item['revision']!=data['revision']:
                raise changed()
            if decision=='accept':
                if db.execute('SELECT COUNT(*) FROM tasks WHERE user_id=?',(uid,)).fetchone()[0]>=tasks.MAX_TASKS:
                    raise FederationError('reminder_copy_limit')
                content = tasks.Task.model_validate(item['reminder'])
                target = tasks.ensure_default_list(db,uid,stamp)
                tasks.insert_task(db,target,content,copy_id(uid,item),stamp)
            item['status'] = 'accepted' if decision=='accept' else 'declined'
            item.pop('reminder',None)
            store(db,name,item)
            return receipt(item)

    @router.post(PATH)
    def incoming():
        data,raw = service.body()
        peer,verified = service.incoming(raw)
        keys = ('id','actor','target','action','expires','revision')
        service.fields(data,(*keys,'reminder') if data.get('action')=='offer' else keys)
        uid,actor_id = identity(data['target']),identity(data['actor'])
        service.m.protection.rate(Request(request),'federation-reminder-peer',240,subject=peer.server_id)
        with service.state.transaction() as connection:
            db,_ = authorize(service,connection,uid,peer.server_id,actor_id)
            result = receive(db,uid,peer.server_id,data,int(time.time()))
        return service.signed_result(peer,verified,result)
