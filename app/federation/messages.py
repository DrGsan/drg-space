"""Private text conversations for mutually accepted federated contacts."""
import json
import re
import time

from flask import request

from app.account_lifecycle import pending
from app.chat_storage import cutoff
from app.modules.preferences import module_enabled
from .identity import FederationError

SEND = 'message_send'
MAX_LENGTH = 4000
PAGE_SIZE = 50
IDENTITY = re.compile(r'[a-f0-9]{32}')


def validate_payload(payload):
    if (not isinstance(payload, dict) or set(payload) != {'message_id', 'text'} or not isinstance(payload['message_id'], str) or
            not IDENTITY.fullmatch(payload['message_id']) or not isinstance(payload['text'], str) or
            not 1 <= len(payload['text']) <= MAX_LENGTH or not payload['text'].strip() or
            '\0' in payload['text']):
        raise FederationError('federated_message_invalid')


def enabled(database, uid):
    row = database.execute('SELECT settings FROM users WHERE id=?', (uid,)).fetchone()
    return bool(row and not pending(database, uid) and module_enabled(json.loads(row[0]), 'chat'))


def authorize(service, connection, uid, peer_id, actor_id):
    service.peer(connection, peer_id)
    service.contact(connection, uid, peer_id, actor_id, accepted=True)
    database = connection.application_connection
    if not enabled(database, uid):
        raise FederationError('federated_messages_disabled')
    return database


def persist(service, connection, peer_id, intent, *, incoming):
    uid, actor_id = ((intent.target_actor_id, intent.actor_id) if incoming else
                     (intent.actor_id, intent.target_actor_id))
    db = authorize(service, connection, uid, peer_id, actor_id)
    return save_message(db, uid, peer_id, actor_id, intent.payload, incoming=incoming)


def save_message(db, uid, peer_id, actor_id, payload, *, incoming):
    address = (uid, peer_id, actor_id, int(incoming), payload['message_id'])
    stamp = int(time.time())
    db.execute('INSERT INTO federation_messages(owner_id,peer_id,actor_id,incoming,client_id,body,created,delivered,seen) '
               'VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(owner_id,peer_id,actor_id,incoming,client_id) DO NOTHING',
               (*address, payload['text'], stamp, int(incoming), int(not incoming)))
    row = db.execute('SELECT body,created FROM federation_messages WHERE owner_id=? AND peer_id=? AND actor_id=? AND incoming=? AND client_id=?',
                     address).fetchone()
    if row['body'] != payload['text'] or row['created'] <= cutoff(stamp):
        raise FederationError('federated_message_conflict')
    return {'message_id': payload['message_id']}


def delivered(service, connection, peer_id, intent):
    db = authorize(service, connection, intent.actor_id, peer_id, intent.target_actor_id)
    db.execute('UPDATE federation_messages SET delivered=1 WHERE owner_id=? AND peer_id=? AND actor_id=? AND incoming=0 AND client_id=?',
               (intent.actor_id, peer_id, intent.target_actor_id, intent.payload['message_id']))


def cursor(raw):
    if isinstance(raw, str) and raw.isascii() and raw.isdigit() and 1 <= len(raw) <= 16:
        raw = int(raw)
    if type(raw) is not int or not 1 <= raw <= 9007199254740991:
        raise FederationError('federated_message_invalid')
    return raw


def catalog(db, uid, stamp):
    rows = db.execute("""
        SELECT p.id AS peer_id,c.actor_id,p.descriptor,f.profile,m.id,m.body,m.created,
          (SELECT COUNT(*) FROM federation_messages n WHERE n.owner_id=c.user_id
            AND n.peer_id=c.peer_id AND n.actor_id=c.actor_id
            AND n.incoming=1 AND n.seen=0 AND n.created>?) AS unread
        FROM federation_contacts c JOIN federation_peers p ON p.id=c.peer_id AND p.active=1
        LEFT JOIN federation_profiles f ON f.user_id=c.user_id AND f.peer_id=c.peer_id AND f.actor_id=c.actor_id
        LEFT JOIN federation_messages m ON m.id=(SELECT MAX(id) FROM federation_messages
            WHERE owner_id=c.user_id AND peer_id=c.peer_id AND actor_id=c.actor_id AND created>?)
        WHERE c.user_id=? AND c.status='accepted' ORDER BY m.id DESC
    """, (cutoff(stamp), cutoff(stamp), uid)).fetchall()
    items = []
    for row in rows:
        profile = json.loads(row['profile'] or '{}')
        items.append(dict(peer_id=row['peer_id'], actor_id=row['actor_id'], unread=row['unread'],
                          origin=json.loads(row['descriptor'])['origin'],
                          name=profile.get('display_name') or profile.get('login') or row['actor_id'],
                          last_message={key:row[key] for key in ('id','body','created')} if row['id'] is not None else None))
    return items


def install(service):
    router = service.router

    @router.get('/api/federation/chats')
    def chat_list():
        uid = service.local_user()
        stamp = int(time.time())
        with service.state.transaction() as connection:
            if not service.identity or not service.enabled(connection):
                return {'items': []}
            db = connection.application_connection
            if not enabled(db, uid):
                return {'items': []}
            return {'items': catalog(db, uid, stamp)}

    @router.get('/api/federation/chats/<peer_id>/<actor_id>')
    def history(peer_id, actor_id):
        uid = service.local_user()
        before = cursor(request.args['before']) if 'before' in request.args else 9007199254740991
        with service.state.transaction() as connection:
            db = authorize(service, connection, uid, peer_id, actor_id)
            records = db.execute('SELECT id,client_id,body,created,incoming,delivered FROM federation_messages '
                                 'WHERE owner_id=? AND peer_id=? AND actor_id=? AND created>? AND id<? ORDER BY id DESC LIMIT ?',
                                 (uid,peer_id,actor_id,cutoff(int(time.time())),before,PAGE_SIZE+1)).fetchall()
            return {'items': [dict(row) for row in reversed(records[:PAGE_SIZE])], 'more':len(records)>PAGE_SIZE}

    @router.post('/api/federation/chats/<peer_id>/<actor_id>/queue')
    def queue(peer_id, actor_id):
        uid = service.local_user()
        body, _ = service.body()
        validate_payload(body)
        with service.state.transaction() as connection:
            db = authorize(service, connection, uid,peer_id,actor_id)
            return save_message(db, uid,peer_id,actor_id,body,incoming=False)

    @router.post('/api/federation/chats/<peer_id>/<actor_id>/read')
    def mark_read(peer_id, actor_id):
        uid = service.local_user()
        body, _ = service.body()
        service.fields(body, ('through',))
        through = cursor(body['through'])
        with service.state.transaction() as connection:
            db = authorize(service, connection, uid,peer_id,actor_id)
            db.execute('UPDATE federation_messages SET seen=1 WHERE owner_id=? AND peer_id=? AND actor_id=? AND incoming=1 AND id<=? AND seen=0',
                       (uid,peer_id,actor_id,through))
        return {'ok': True}
