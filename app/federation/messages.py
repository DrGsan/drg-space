"""Private conversations for mutually accepted federated contacts."""
import json
import re
import time

from flask import request

from app.account_lifecycle import pending
from app.chat_storage import cutoff
from app.http import Request
from app.modules.preferences import module_enabled
from . import chat_preferences
from .identity import FederationError

SEND = 'message_send'
MAX_LENGTH = 4000
PAGE_SIZE = 50
IDENTITY = re.compile(r'[a-f0-9]{32}')
NOTICE = 'federation_message'
FILE_PREFIX = '\0DRG-FILE-1\n'


def attachments(content):
    """Keep the original single-file wire format and signed payload intact."""
    return [content['attachment']] if 'attachment' in content else content.get('attachments', [])


def validate_payload(payload, *, upload=False):
    fields = {'message_id','text'}
    if (not isinstance(payload, dict) or set(payload) not in (fields, fields | {'attachment'}, fields | {'attachments'}) or
            not isinstance(payload['message_id'], str) or
            not IDENTITY.fullmatch(payload['message_id']) or not isinstance(payload['text'], str) or
            len(payload['text']) > MAX_LENGTH or (set(payload)==fields and not payload['text'].strip()) or
            '\0' in payload['text']):
        raise FederationError('federated_message_invalid')
    try:
        payload['text'].encode('utf-8')
    except UnicodeEncodeError:
        raise FederationError('federated_message_invalid') from None
    if set(payload)!=fields:
        from .message_files import validate_attachments
        validate_attachments(attachments(payload), upload=upload)


def decode(body):
    return json.loads(body[len(FILE_PREFIX):]) if body.startswith(FILE_PREFIX) else {'text':body}


def present(row):
    content = decode(row['body'])
    content['body'] = content.pop('text')
    return dict(row) | content


def preview(body):
    content = decode(body)
    return content['text'] or ', '.join(file['name'] for file in attachments(content))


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
    if not incoming and attachments(intent.payload):
        from .message_files import verify_outgoing
        verify_outgoing(db,uid,peer_id,actor_id,intent.payload)
    return save_message(db, uid, peer_id, actor_id, intent.payload, incoming=incoming)


def save_message(db, uid, peer_id, actor_id, payload, *, incoming):
    address = (uid, peer_id, actor_id, int(incoming), payload['message_id'])
    stamp = int(time.time())
    body = payload['text']
    if attachments(payload):
        content = {key:value for key,value in payload.items() if key!='message_id'}
        body = FILE_PREFIX + json.dumps(content,ensure_ascii=False,sort_keys=True)
    inserted = db.execute('INSERT INTO federation_messages(owner_id,peer_id,actor_id,incoming,client_id,body,created,delivered,seen) '
                          'VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(owner_id,peer_id,actor_id,incoming,client_id) DO NOTHING',
                          (*address, body, stamp, int(incoming), int(not incoming)))
    row = db.execute('SELECT id,body,created FROM federation_messages WHERE owner_id=? AND peer_id=? AND actor_id=? AND incoming=? AND client_id=?',
                     address).fetchone()
    if row['body'] != body or row['created'] <= cutoff(stamp):
        raise FederationError('federated_message_conflict')
    if incoming and inserted.rowcount:
        prefs = chat_preferences.read(db, uid, peer_id, actor_id)
        if prefs['mute_until'] <= stamp:
            profile = db.execute('SELECT profile FROM federation_profiles WHERE user_id=? AND peer_id=? AND actor_id=?',
                                 (uid, peer_id, actor_id)).fetchone()
            person = json.loads(profile[0]) if profile else {}
            name = prefs['nickname'] or person.get('display_name') or person.get('login') or actor_id
            from app.notifications import notify
            notify(db, uid, NOTICE, {'space_id': conversation_id(peer_id, actor_id), 'message_id': row['id'],
                                    'actor': name, 'preview': preview(row['body'])[:500]}, stamp)
    return {'message_id': payload['message_id']}


def conversation_id(peer_id, actor_id):
    return f'federation:{peer_id}:{actor_id}'


def notice_message(db, uid, notice, stamp, *, delivery=False):
    sid = notice.get('space_id')
    match = re.fullmatch(r'federation:([a-f0-9]{32}):([a-f0-9]{32})', sid) if isinstance(sid, str) else None
    message_id = notice.get('message_id')
    if not match or type(message_id) is not int or not enabled(db, uid):
        return None
    active = db.execute("SELECT value FROM federation_metadata WHERE key='enabled'").fetchone()
    if not active or active[0] != 'true':
        return None
    peer_id, actor_id = match.groups()
    prefs = chat_preferences.read(db, uid, peer_id, actor_id)
    if delivery and prefs['mute_until'] > stamp:
        return None
    row = db.execute("""
        SELECT m.body FROM federation_messages m
        JOIN federation_contacts c ON c.user_id=m.owner_id AND c.peer_id=m.peer_id AND c.actor_id=m.actor_id
        JOIN federation_peers p ON p.id=m.peer_id AND p.active=1
        WHERE m.owner_id=? AND m.peer_id=? AND m.actor_id=? AND m.id=? AND m.incoming=1
          AND m.created>? AND c.status='accepted' AND (m.seen=0 OR ?=0)
    """, (uid,peer_id,actor_id,message_id,chat_preferences.history_cutoff(prefs,stamp),int(delivery))).fetchone()
    return {'body':preview(row['body'])} if row else None


def dismiss_notices(db, uid, peer_id, actor_id, through=None):
    sid = conversation_id(peer_id, actor_id)
    for row in db.execute('SELECT id,payload FROM notifications WHERE user_id=? AND kind=? AND read=0', (uid,NOTICE)).fetchall():
        payload = json.loads(row['payload'])
        if payload.get('space_id') == sid and (through is None or payload.get('message_id',0) <= through):
            db.execute('UPDATE notifications SET read=1 WHERE id=? AND user_id=?', (row['id'],uid))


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
    preferences = chat_preferences.for_user(db, uid)
    items = []
    for row in rows:
        peer_id, actor_id = row['peer_id'], row['actor_id']
        prefs = preferences.get(f'{peer_id}:{actor_id}', chat_preferences.DEFAULTS)
        profile = json.loads(row['profile'] or '{}')
        name = profile.get('display_name') or profile.get('login') or actor_id
        last, unread = row, row['unread']
        if prefs['retention']:
            since = chat_preferences.history_cutoff(prefs, stamp)
            last = db.execute('SELECT id,body,created FROM federation_messages WHERE owner_id=? AND peer_id=? '
                              'AND actor_id=? AND created>? ORDER BY id DESC LIMIT 1', (uid,peer_id,actor_id,since)).fetchone()
            unread = db.execute('SELECT COUNT(*) FROM federation_messages WHERE owner_id=? AND peer_id=? '
                                'AND actor_id=? AND created>? AND incoming=1 AND seen=0', (uid,peer_id,actor_id,since)).fetchone()[0]
        items.append(dict(peer_id=peer_id, actor_id=actor_id, unread=unread,
                          origin=json.loads(row['descriptor'])['origin'],
                          name=prefs['nickname'] or name, profile_name=name, login=profile.get('login') or '',
                          last_message={'id':last['id'],'body':preview(last['body']),'created':last['created']}
                          if last and last['id'] is not None else None,
                          **prefs))
    return items


def page(db, owner, peer, actor_id, before, since, limit):
    return db.execute('SELECT id,client_id,body,created,incoming,delivered FROM federation_messages '
                      'WHERE owner_id=? AND peer_id=? AND actor_id=? AND created>? AND id<? ORDER BY id DESC LIMIT ?',
                      (owner,peer,actor_id,since,before,limit)).fetchall()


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
            prefs = chat_preferences.read(db, uid, peer_id, actor_id)
            since = chat_preferences.history_cutoff(prefs, int(time.time()))
            records = page(db, uid, peer_id, actor_id, before, since, PAGE_SIZE+1)
            return {'items': [present(row) for row in reversed(records[:PAGE_SIZE])], 'more':len(records)>PAGE_SIZE,
                    'retention_cutoff': since, 'preferences': prefs}

    @router.get('/api/federation/chats/<peer_id>/<actor_id>/search')
    def search(peer_id, actor_id):
        uid = service.local_user()
        query = request.args.get('q', '').strip().casefold()
        if not 1 <= len(query) <= 120:
            raise FederationError('invalid_fields')
        before = cursor(request.args['before']) if 'before' in request.args else 9007199254740991
        service.m.protection.rate(Request(request), 'federated-chat-search', 60, subject=uid)
        with service.state.transaction() as connection:
            db = authorize(service, connection, uid, peer_id, actor_id)
            prefs = chat_preferences.read(db, uid, peer_id, actor_id)
            since = chat_preferences.history_cutoff(prefs, int(time.time()))
            rows = page(db, uid, peer_id, actor_id, before, since, 501)
            items = []
            scanned = 0
            for row in rows[:500]:
                scanned += 1
                item = present(row)
                if query in item['body'].casefold() or any(query in file['name'].casefold() for file in attachments(item)):
                    items.append(item)
                if len(items) == PAGE_SIZE:
                    break
            return {'items': items[::-1], 'next_before': rows[scanned-1]['id'] if scanned < len(rows) else None}

    @router.put('/api/federation/chats/<peer_id>/<actor_id>/preferences')
    def update_preferences(peer_id, actor_id):
        uid = service.local_user()
        body, _ = service.body()
        stamp = int(time.time())
        changes = chat_preferences.change(body, stamp)
        with service.state.transaction() as connection:
            db = authorize(service, connection, uid, peer_id, actor_id)
            existing = chat_preferences.read(db, uid, peer_id, actor_id)
            prefs = existing | changes
            if prefs['retention'] != existing['retention']:
                since = max(chat_preferences.history_cutoff(value, stamp) for value in (existing, prefs))
                db.execute('DELETE FROM federation_messages WHERE owner_id=? AND peer_id=? AND actor_id=? AND created<=?',
                           (uid, peer_id, actor_id, since))
                from .message_files import purge
                purge(db,stamp,uid)
                prefs['history_version'] += 1
            chat_preferences.save(db, uid, peer_id, actor_id, prefs)
        return prefs

    @router.delete('/api/federation/chats/<peer_id>/<actor_id>/history')
    def clear_history(peer_id, actor_id):
        uid = service.local_user()
        with service.state.transaction() as connection:
            db = authorize(service, connection, uid, peer_id, actor_id)
            db.execute('DELETE FROM federation_messages WHERE owner_id=? AND peer_id=? AND actor_id=?',
                       (uid, peer_id, actor_id))
            from .message_files import discard_drafts, purge
            discard_drafts(db,uid,peer_id,actor_id)
            purge(db,int(time.time()),uid)
            dismiss_notices(db, uid, peer_id, actor_id)
            prefs = chat_preferences.read(db, uid, peer_id, actor_id)
            prefs['history_version'] += 1
            chat_preferences.save(db, uid, peer_id, actor_id, prefs)
        return prefs

    @router.post('/api/federation/chats/<peer_id>/<actor_id>/queue')
    def queue(peer_id, actor_id):
        uid = service.local_user()
        body, _ = service.body()
        validate_payload(body)
        if attachments(body):
            raise FederationError('federated_message_invalid')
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
            dismiss_notices(db, uid, peer_id, actor_id, through)
        return {'ok': True}
