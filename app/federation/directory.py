"""Opt-in address discovery between independently trusted Space servers."""
from concurrent.futures import ThreadPoolExecutor
import json
import re
import time
from urllib.parse import urlsplit
from uuid import uuid4

from app.account_lifecycle import pending
from app.http import Request
from flask import request

from .identity import FederationError, normalize_origin

PATH = '/_drg/federation/v1/directory'
LOCAL = '/api/federation/directory'
LOOKUP_SETTING = 'federation_discoverable'
PENDING = 'federation-directory-pending:'
ACCEPTED = 'directory:'
REQUEST_LIFETIME = 7 * 86400
IDENTITY = re.compile('[a-f0-9]{32}')
LOGIN = re.compile('[a-z0-9_.-]{3,40}')


def site_origin(value):
    try:
        return normalize_origin(value)
    except ValueError:
        raise FederationError('directory_address_invalid') from None


def address(value):
    if not isinstance(value, str) or len(value) > 350:
        raise FederationError('directory_address_invalid')
    parts = value.strip().removeprefix('@').lower().split('@')
    if len(parts) != 2 or not LOGIN.fullmatch(parts[0]) or '/' in parts[1] or '\\' in parts[1]:
        raise FederationError('directory_address_invalid')
    return parts[0], site_origin('https://' + parts[1])


def account(db, uid):
    row = db.execute('SELECT login,settings FROM users WHERE id=?', (uid,)).fetchone()
    if not row or pending(db, uid):
        raise FederationError('directory_person_unavailable')
    return row['login'], json.loads(row['settings'])


def person(db, login, site):
    row = db.execute('SELECT id FROM users WHERE login=?', (login,)).fetchone()
    if not row or pending(db, row['id']):
        return None
    actual, settings = account(db, row['id'])
    if settings.get(LOOKUP_SETTING) is not True:
        return None
    return {'actor_id':row['id'], 'login':actual, 'name':settings.get('profile',{}).get('display_name') or actual,
            'address':'@'+actual+'@'+urlsplit(site).netloc}


def read(db, key):
    row = db.execute('SELECT value FROM app_settings WHERE key=?', (key,)).fetchone()
    return json.loads(row[0]) if row else None


def write(db, key, value):
    db.execute('INSERT INTO app_settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
               (key,json.dumps(value,separators=(',',':'))))


def records(db, uid, direction):
    prefix = f'{PENDING}{uid}:{direction}:'
    now = int(time.time())
    values = []
    for row in db.execute('SELECT key,value FROM app_settings WHERE key LIKE ?', (prefix+'%',)).fetchall():
        value = json.loads(row['value'])
        if value['expires'] <= now:
            db.execute('DELETE FROM app_settings WHERE key=?', (row['key'],))
        else:
            values.append(value)
    return values


def request_key(uid, direction, request_id):
    return f'{PENDING}{uid}:{direction}:{request_id}'


def purge(db, now):
    for row in db.execute('SELECT key,value FROM app_settings WHERE key LIKE ?', (PENDING+'%',)).fetchall():
        if json.loads(row['value'])['expires'] <= now:
            db.execute('DELETE FROM app_settings WHERE key=?', (row['key'],))


def request_id(value):
    if not isinstance(value,str) or not IDENTITY.fullmatch(value):
        raise FederationError('directory_request_unavailable')
    return value


def install(service, package_for, parse_package, store_contact):
    router = service.router

    def own_site():
        return site_origin(service.m.PUBLIC_URL)

    def send(peer, action, **data):
        try:
            return service.transport.post(peer, PATH, {'action':action, **data}, int(time.time()))
        except FederationError as error:
            if str(error) == 'peer_rejected_404':
                raise FederationError('directory_peer_unsupported') from None
            if str(error) == 'peer_rejected_403':
                raise FederationError('directory_person_unavailable') from None
            raise

    def target_peer(site):
        hostname = urlsplit(site).hostname
        with service.state.transaction() as connection:
            service.guard(connection)
            peers = [service.peer(connection,row[0]) for row in connection.execute(
                'SELECT id FROM peers WHERE active=1 ORDER BY id')]
        # A trusted server cannot announce an address under another server's domain.
        peers = [peer for peer in peers if urlsplit(peer.origin).hostname == hostname]
        if not peers or len(peers) > 16:
            raise FederationError('directory_server_unavailable')

        def match(peer):
            try:
                return peer if send(peer,'site').get('site') == site else None
            except FederationError:
                return None
        with ThreadPoolExecutor(max_workers=8) as executor:
            found = [peer for peer in executor.map(match, peers) if peer is not None]
        if len(found) != 1:
            raise FederationError('directory_server_unavailable')
        return found[0]

    def known_package(connection, value, peer):
        package = parse_package(value)
        pin = connection.execute('SELECT tls_pin FROM peers WHERE id=? AND active=1',(peer.server_id,)).fetchone()
        if package[0] != peer or not pin or package[3] != pin[0]:
            raise FederationError('peer_pin_changed')
        return package

    def connect(connection, uid, package, identifier):
        db = connection.application_connection
        peer,card = package[:2]
        account(db, uid)
        store_contact(connection,uid,package)
        db.execute("UPDATE federation_contacts SET status='accepted',invitation=? WHERE user_id=? AND peer_id=? AND actor_id=? AND status!='accepted'",
                   (ACCEPTED+identifier,uid,peer.server_id,card.actor_id))

    @router.get(LOCAL + '/settings')
    def settings():
        uid = service.local_user()
        with service.state.transaction() as connection:
            _, current = account(connection.application_connection,uid)
            return {'enabled':current.get(LOOKUP_SETTING) is True,
                    'site':own_site() if service.identity else ''}

    @router.put(LOCAL + '/settings')
    def update_settings():
        uid = service.local_user()
        data,_ = service.body()
        service.fields(data,('enabled',))
        if type(data['enabled']) is not bool:
            raise FederationError('invalid_fields')
        with service.state.transaction() as connection:
            service.guard(connection)
            db = connection.application_connection
            _, current = account(db,uid)
            current[LOOKUP_SETTING] = data['enabled']
            db.execute('UPDATE users SET settings=? WHERE id=?',(json.dumps(current),uid))
        return {'enabled':data['enabled']}

    @router.post(LOCAL + '/lookup')
    def lookup():
        uid = service.local_user()
        data,_ = service.body()
        service.fields(data,('address',))
        login,site = address(data['address'])
        if site == own_site():
            return {'local':True,'login':login}
        service.m.protection.rate(Request(request),'directory-lookup',25,subject=uid)
        peer = target_peer(site)
        result = send(peer,'lookup',login=login,site=site)
        if not result.get('person'):
            raise FederationError('directory_person_unavailable')
        return {'person':result['person'],'peer_id':peer.server_id}

    @router.post(LOCAL + '/request')
    def create_request():
        uid = service.local_user()
        data,_ = service.body()
        service.fields(data,('peer_id','actor_id','device_id'))
        peer_id,actor_id = request_id(data['peer_id']),request_id(data['actor_id'])
        service.m.protection.rate(Request(request),'directory-request',12,subject=uid)
        with service.state.transaction() as connection:
            peer = service.peer(connection,peer_id)
            db = connection.application_connection
            account(db,uid)
            card = package_for(connection,uid,data['device_id'])
            old = db.execute('SELECT status FROM federation_contacts WHERE user_id=? AND peer_id=? AND actor_id=?',
                             (uid,peer_id,actor_id)).fetchone()
            if old and old[0]=='accepted':
                return {'status':'accepted'}
            existing = records(db,uid,'out')
            offer = next((row for row in existing if row['peer']==peer_id and row['actor']==actor_id and row['status']=='pending'),None)
            if not offer:
                if len(existing)>=40:
                    raise FederationError('directory_request_limit')
                offer = dict(id=uuid4().hex,peer=peer_id,actor=actor_id,device=data['device_id'],
                             status='pending',expires=int(time.time())+REQUEST_LIFETIME)
                write(db,request_key(uid,'out',offer['id']),offer)
            elif offer['device'] != data['device_id']:
                raise FederationError('contact_device_changed')
        send(peer,'offer',id=offer['id'],target=actor_id,card=card,site=own_site())
        return {'status':'pending'}

    @router.get(LOCAL + '/requests')
    def incoming_requests():
        uid = service.local_user()
        with service.state.transaction() as connection:
            if not service.identity or not service.enabled(connection):
                return {'items':[]}
            db = connection.application_connection
            account(db,uid)
            return {'items':[
                {'id':row['id'], 'from':row['peer'],'profile':row['card'].get('profile',{}),'site':row['site'],'status':row['status']}
                for row in records(db,uid,'in') if row['status'] in ('pending','accepting')
                and db.execute('SELECT 1 FROM federation_peers WHERE id=? AND active=1',(row['peer'],)).fetchone()
            ]}

    @router.post(LOCAL + '/requests/<peer_id>/<identifier>/<decision>')
    def answer(peer_id,identifier,decision):
        uid = service.local_user()
        data,_ = service.body()
        service.fields(data,('device_id',) if decision=='accept' else ())
        if decision not in ('accept','decline'):
            raise FederationError('invalid_fields')
        peer_id,identifier = request_id(peer_id),request_id(identifier)
        key = request_key(uid,'in',peer_id+':'+identifier)
        with service.state.transaction() as connection:
            peer = service.peer(connection,peer_id)
            db = connection.application_connection
            account(db,uid)
            offer = read(db,key)
            if not offer or offer['expires'] <= int(time.time()) or offer['status'] not in ('pending','accepting'):
                raise FederationError('directory_request_unavailable')
            if decision=='decline':
                if offer['status']!='pending':
                    raise FederationError('directory_request_unavailable')
                write(db,key,offer|{'status':'declined'})
                return {'status':'declined'}
            card = package_for(connection,uid,data['device_id'])
            remote = known_package(connection,offer['card'],peer)
            if offer.get('device',data['device_id']) != data['device_id']:
                raise FederationError('contact_device_changed')
            write(db,key,offer|{'status':'accepting','device':data['device_id']})
        send(peer,'accept',id=identifier,target=remote[1].actor_id,card=card)
        with service.state.transaction() as connection:
            peer = service.peer(connection,peer_id)
            db = connection.application_connection
            current = read(db,key)
            if not current or current['status'] not in ('accepting','accepted') or current['expires']<=int(time.time()):
                raise FederationError('directory_request_unavailable')
            service.local_device(connection,uid,data['device_id'])
            if current['status']=='accepted':
                service.confirmed_card(connection,uid,peer_id,remote[1].actor_id,remote[1].device_id)
            else:
                connect(connection,uid,known_package(connection,current['card'],peer),identifier)
                write(db,key,current|{'status':'accepted'})
        return {'status':'accepted','card':offer['card']}

    @router.get(LOCAL + '/card/<peer_id>/<actor_id>')
    def accepted_card(peer_id, actor_id):
        uid = service.local_user()
        peer_id,actor_id = request_id(peer_id),request_id(actor_id)
        with service.state.transaction() as connection:
            peer = service.peer(connection,peer_id)
            contact = service.contact(connection,uid,peer_id,actor_id,accepted=True)
            db = connection.application_connection
            if not contact['invitation'].startswith(ACCEPTED):
                raise FederationError('contact_not_confirmed')
            card = service.confirmed_card(connection,uid,peer_id,actor_id,json.loads(contact['card'])['device_id'])
            material = db.execute('SELECT p.tls_pin,t.certificate FROM federation_peers p JOIN federation_peer_certificates t ON t.peer_id=p.id WHERE p.id=?',(peer_id,)).fetchone()
            profile = db.execute('SELECT profile FROM federation_profiles WHERE user_id=? AND peer_id=? AND actor_id=?',(uid,peer_id,actor_id)).fetchone()
            if not material:
                raise FederationError('peer_certificate_required')
            return {'version':1,'server':peer.model_dump(mode='json'),'actor':card.model_dump(),
                    'transport':{'certificate_pem':material['certificate'],'fingerprint':material['tls_pin']},
                    'profile':json.loads(profile[0]) if profile else {}}

    @router.post(PATH)
    def incoming():
        data,raw = service.body()
        peer,verified = service.incoming(raw)
        service.m.protection.rate(Request(request),'directory-peer',100,subject=peer.server_id)
        action = data.get('action')
        with service.state.transaction() as connection:
            service.peer(connection,peer.server_id)
            db = connection.application_connection
            if action=='site':
                service.fields(data,('action',))
                value={'site':own_site()}
            elif action=='lookup':
                service.fields(data,('action','login','site'))
                if data['site']!=own_site() or not isinstance(data['login'],str) or not LOGIN.fullmatch(data['login']):
                    raise FederationError('directory_address_invalid')
                value={'person':person(db,data['login'],own_site())}
            elif action in ('offer','accept'):
                service.fields(data,('action','id','target','card','site') if action=='offer' else ('action','id','target','card'))
                identifier,uid=request_id(data['id']),request_id(data['target'])
                _,settings = account(db,uid)
                package = known_package(connection,data['card'],peer)
                if action=='offer':
                    key=request_key(uid,'in',peer.server_id+':'+identifier)
                    current=read(db,key)
                    if settings.get(LOOKUP_SETTING) is not True:
                        raise FederationError('directory_person_unavailable')
                    advertised = site_origin(data['site'])
                    if urlsplit(advertised).hostname != urlsplit(peer.origin).hostname:
                        raise FederationError('directory_address_invalid')
                    if not current:
                        if len(records(db,uid,'in'))>=80:
                            raise FederationError('directory_request_limit')
                        write(db,key,dict(id=identifier,peer=peer.server_id,card=data['card'],site=advertised,
                                         status='pending',expires=int(time.time())+REQUEST_LIFETIME))
                    elif current['expires']<=int(time.time()) or current['card']!=data['card']:
                        raise FederationError('directory_request_unavailable')
                    value={'status':current['status'] if current else 'pending'}
                else:
                    key=request_key(uid,'out',identifier)
                    current=read(db,key)
                    if (not current or current['expires']<=int(time.time()) or current['peer']!=peer.server_id
                            or current['actor']!=package[1].actor_id or current['status'] not in ('pending','accepted')):
                        raise FederationError('directory_request_unavailable')
                    service.local_device(connection,uid,current['device'])
                    if current['status']=='accepted':
                        service.confirmed_card(connection,uid,peer.server_id,package[1].actor_id,package[1].device_id)
                    else:
                        connect(connection,uid,package,identifier)
                        write(db,key,current|{'status':'accepted'})
                    value={'status':'accepted'}
            else:
                raise FederationError('invalid_fields')
        return service.signed_result(peer,verified,value)
