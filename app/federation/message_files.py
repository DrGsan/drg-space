"""Stream private files for a single authorized federated chat message."""
import base64
import hashlib
import json
import re
import secrets
import time
from contextlib import suppress
from urllib.parse import quote

from flask import Response, request

from app.chat_storage import DRAFT_SECONDS, FEDERATED_FILE_PREFIX, MAX_ATTACHMENT, retire
from app.file_store import CHUNK, file_store
from app.http import HTTPError, Request
from app.modules.files import filename
from app.quota import charge, summary

from . import chat_preferences, messages
from .actors import canonical
from .identity import FederationError

PATH = '/_drg/federation/v1/chats/attachment'
LOCAL = '/api/federation/chats/<peer_id>/<actor_id>/attachments'
HEADER_LIMIT = 36 * 1024
MAX_ATTACHMENTS = 10
BATCH_PREFIX = FEDERATED_FILE_PREFIX + 'batch:'
MIME = 'application/octet-stream'
DIGEST = re.compile('[a-f0-9]{64}')


def fail(code, status):
    error = FederationError(code)
    error.status_code = status
    raise error


def validate_attachments(files, *, upload=False):
    if not isinstance(files,list):
        raise FederationError('federated_message_invalid')
    if not 1<=len(files)<=MAX_ATTACHMENTS:
        fail('federated_attachment_count',413)
    fields = {'name','size'} if upload else {'name','size','sha256'}
    for value in files:
        if not isinstance(value,dict) or set(value)!=fields:
            raise FederationError('federated_message_invalid')
        if not upload and (not isinstance(value['sha256'],str) or not DIGEST.fullmatch(value['sha256'])):
            raise FederationError('federated_message_invalid')
        try:
            if filename(value['name'])!=value['name']:
                raise ValueError()
            value['name'].encode('utf-8')
        except (HTTPError,ValueError):
            raise FederationError('federated_message_invalid') from None
        if type(value['size']) is not int or not 1<=value['size']<=MAX_ATTACHMENT:
            fail('federated_attachment_size',413)


def batch_key(uid,peer,actor,mid):
    conversation = hashlib.sha256(canonical([uid,peer,actor])).hexdigest()
    return f'{BATCH_PREFIX}{conversation}:{mid}'


def file_id(row, index=None):
    # Single-file IDs predate batches. Indexed objects retain their draft ID
    # and version becomes message ID + 1 in the publication transaction.
    if index is None:
        return FEDERATED_FILE_PREFIX+str(row['id'])
    key = batch_key(row['owner_id'],row['peer_id'],row['actor_id'],row['client_id'])
    return f'{key}:{index}'


def message(db, uid, peer, actor, mid, incoming):
    if not isinstance(mid,str) or not messages.IDENTITY.fullmatch(mid):
        fail('federated_attachment_missing',404)
    since = chat_preferences.history_cutoff(chat_preferences.read(db,uid,peer,actor),int(time.time()))
    row = db.execute('SELECT * FROM federation_messages WHERE owner_id=? AND peer_id=? AND actor_id=? '
                     'AND incoming=? AND client_id=? AND created>?',(uid,peer,actor,int(incoming),mid,since)).fetchone()
    content = messages.decode(row['body']) if row else {}
    if not messages.attachments(content):
        fail('federated_attachment_missing',404)
    return row,content


def attachment_at(content,index):
    files = messages.attachments(content)
    if type(index) is not int or not 0<=index<len(files):
        fail('federated_attachment_missing',404)
    return files[index]


def backing_file(db, row, content, index):
    attachment = attachment_at(content,index)
    indexed = 'attachments' in content
    fid = file_id(row,index if indexed else None)
    version = row['id']+1 if indexed else 1
    file = db.execute("SELECT id,object_id,name,size FROM files WHERE id=? AND user_id=? AND version=? "
                      "AND kind='file' AND parent_id IS NULL AND deleted IS NULL",
                      (fid,row['owner_id'],version)).fetchone()
    if not file or file['size']!=attachment['size'] or file['name']!=attachment['name'] or not file['object_id']:
        fail('federated_attachment_missing',404)
    return file


def verify_outgoing(db,uid,peer,actor,payload):
    row,content = message(db,uid,peer,actor,payload['message_id'],False)
    if payload!={'message_id':row['client_id'],**content}:
        fail('federated_message_conflict',409)
    for index in range(len(messages.attachments(content))):
        backing_file(db,row,content,index)


def discard_drafts(db,uid,peer,actor,mid=''):
    # A completed upload is immutable, even when cancellation races the last request.
    prefix = batch_key(uid,peer,actor,mid)
    for row in db.execute('SELECT id,object_id FROM files WHERE user_id=? AND version=1 AND id LIKE ?',
                          (uid,prefix+'%')).fetchall():
        retire(db,row,int(time.time()))
    db.execute('DELETE FROM app_settings WHERE key LIKE ?',(prefix+'%',))


def purge(db, stamp, uid=None, *, snapshot=False):
    # Snapshots omit drafts and queued messages. Live cleanup gives a batch
    # the same lifetime as an ordinary chat draft, starting at its first file.
    query = ("SELECT f.id,f.object_id FROM files f WHERE f.id LIKE ? AND CASE "
             "WHEN f.version>1 THEN NOT EXISTS (SELECT 1 FROM federation_messages m "
             "WHERE m.id=f.version-1 AND m.owner_id=f.user_id AND m.incoming=0) "
             "WHEN f.id LIKE ? THEN (?=1 OR f.created<=?) "
             "ELSE NOT EXISTS (SELECT 1 FROM federation_messages m WHERE m.owner_id=f.user_id "
             "AND m.incoming=0 AND f.id=? || CAST(m.id AS TEXT)) END")
    parameters = (FEDERATED_FILE_PREFIX+'%',BATCH_PREFIX+'%',int(snapshot),stamp-DRAFT_SECONDS,FEDERATED_FILE_PREFIX)
    if uid:
        query += ' AND f.user_id=?'
        parameters += (uid,)
    for row in db.execute(query,parameters).fetchall():
        if snapshot:
            db.execute('DELETE FROM files WHERE id=?',(row['id'],))
        else:
            retire(db,row,stamp)
    db.execute("DELETE FROM app_settings WHERE key LIKE ? AND NOT EXISTS "
               "(SELECT 1 FROM files WHERE id=app_settings.key || ':0' AND version=1)",(BATCH_PREFIX+'%',))


def upload_header():
    if request.mimetype!=MIME or request.headers.get('Content-Encoding'):
        fail('federated_message_invalid',422)
    raw = request.stream.read(4)
    length = int.from_bytes(raw,'big')
    if len(raw)!=4 or not 1<=length<=HEADER_LIMIT:
        fail('federated_message_invalid',422)
    encoded = request.stream.read(length)
    try:
        if len(encoded)!=length:
            raise ValueError()
        data = json.loads(encoded)
        if not isinstance(data,dict):
            raise ValueError()
        if set(data)=={'message_id','text','name','size'}:
            index = 0
            payload = {'message_id':data['message_id'],'text':data['text'],
                       'attachment':{'name':data['name'],'size':data['size']}}
        elif set(data)=={'message_id','text','attachments','index'}:
            index = data.pop('index')
            payload = data
        else:
            raise ValueError()
        messages.validate_payload(payload,upload=True)
        files = messages.attachments(payload)
        if type(index) is not int or not 0<=index<len(files):
            raise ValueError()
    except FederationError:
        raise
    except (ValueError,TypeError,RecursionError):
        fail('federated_message_invalid',422)
    if request.content_length is not None and request.content_length!=4+length+files[index]['size']:
        fail('federated_attachment_incomplete',422)
    return payload,index


def manifest_digest(content):
    metadata = [(item['name'],item['size']) for item in messages.attachments(content)]
    return hashlib.sha256(canonical([content['text'],'attachments' in content,metadata])).hexdigest()


def upload_state(db,uid,peer,actor,payload,index,key):
    mid = payload['message_id']
    stamp = int(time.time())
    current = db.execute('SELECT body,created FROM federation_messages WHERE owner_id=? AND peer_id=? AND actor_id=? '
                         'AND incoming=0 AND client_id=?',(uid,peer,actor,mid)).fetchone()
    fingerprint = manifest_digest(payload)
    if current:
        content = messages.decode(current['body'])
        since = chat_preferences.history_cutoff(chat_preferences.read(db,uid,peer,actor),stamp)
        if current['created']<=since or manifest_digest(content)!=fingerprint:
            fail('federated_message_conflict',409)
        return {'hashes':[file['sha256'] for file in messages.attachments(content)]}
    pending = db.execute('SELECT value FROM app_settings WHERE key=?',(key,)).fetchone()
    draft = json.loads(pending[0]) if pending else {'digest':fingerprint,'hashes':[],'created':stamp}
    if draft['digest']!=fingerprint or draft['created']<=stamp-DRAFT_SECONDS:
        fail('federated_message_conflict',409)
    if index>len(draft['hashes']):
        fail('federated_attachment_incomplete',422)
    if index==len(draft['hashes']):
        remaining = messages.attachments(payload)[index:]
        size = sum(charge('files',file | {'mime':MIME}) for file in remaining)
        quota = summary(db,uid)
        if quota['limit_bytes'] is not None and quota['used_bytes']+size>quota['limit_bytes']:
            fail('storage_quota_exceeded',413)
    return draft


def store_upload(db,uid,peer,actor,payload,index,key,draft,object_id,digest):
    files = messages.attachments(payload)
    hashes = draft['hashes']
    final = index==len(files)-1
    replay = index<len(hashes)
    if replay:
        if digest!=hashes[index]:
            fail('federated_message_conflict',409)
    elif not object_id:
        fail('federated_attachment_incomplete',422)
    else:
        hashes.append(digest)
    if final:
        for file,checksum in zip(files,hashes,strict=True):
            file['sha256'] = checksum
    if replay:
        if final:
            verify_outgoing(db,uid,peer,actor,payload)
        return False
    stamp = int(time.time())
    fid,version = f'{key}:{index}',1
    if final:
        messages.save_message(db,uid,peer,actor,payload,incoming=False)
        row,_ = message(db,uid,peer,actor,payload['message_id'],False)
        if 'attachments' in payload:
            version = row['id']+1
            changed = db.execute('UPDATE files SET version=? WHERE user_id=? AND version=1 AND id LIKE ?',
                                 (version,uid,key+':%'))
            if changed.rowcount!=index:
                fail('federated_attachment_incomplete',422)
            db.execute('DELETE FROM app_settings WHERE key=?',(key,))
        else:
            fid = file_id(row)
    else:
        db.execute('INSERT INTO app_settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                   (key,json.dumps(draft)))
    file = files[index]
    db.execute('INSERT INTO files(id,user_id,kind,name,mime,size,object_id,created,updated,version) '
               'VALUES(?,?,?,?,?,?,?,?,?,?)',
               (fid,uid,'file',file['name'],MIME,file['size'],object_id,draft['created'],stamp,version))
    return True


def install(service):
    router = service.router
    objects = file_store(service.m.db,service.m.DATA)

    @router.post(LOCAL)
    def upload(peer_id,actor_id):
        uid = service.local_user()
        service.m.protection.rate(Request(request),'federated-attachment-upload',30,subject=uid)
        payload,index = upload_header()
        key = batch_key(uid,peer_id,actor_id,payload['message_id'])
        files = messages.attachments(payload)
        size = files[index]['size']
        with service.state.transaction() as connection:
            db = messages.authorize(service,connection,uid,peer_id,actor_id)
            draft = upload_state(db,uid,peer_id,actor_id,payload,index,key)
        # Repeated requests verify the supplied bytes without consuming quota twice.
        object_id = secrets.token_hex(16) if index==len(draft['hashes']) else None
        writer = objects.writer(object_id,new_object=True) if object_id else None
        replay = hashlib.sha256() if not writer else None
        keep = False
        try:
            remaining = size
            while remaining:
                body = request.stream.read(min(CHUNK,remaining))
                if not body:
                    fail('federated_attachment_incomplete',422)
                if writer:
                    writer.write(body)
                else:
                    replay.update(body)
                remaining -= len(body)
            if request.stream.read(1):
                fail('federated_attachment_incomplete',422)
            written,digest = writer.finish() if writer else (size,replay.hexdigest())
            if written!=size:
                fail('federated_attachment_incomplete',422)
            with service.state.transaction() as connection:
                db = messages.authorize(service,connection,uid,peer_id,actor_id)
                draft = upload_state(db,uid,peer_id,actor_id,payload,index,key)
                stored = store_upload(db,uid,peer_id,actor_id,payload,index,key,draft,object_id,digest)
            keep = stored
            return payload if index==len(files)-1 else {'pending':True}
        finally:
            if writer and not keep:
                with suppress(Exception):
                    writer.abort()

    @router.delete(LOCAL+'/<mid>')
    def cancel(peer_id,actor_id,mid):
        uid = service.local_user()
        service.m.protection.rate(Request(request),'federated-attachment-cancel',30,subject=uid)
        if not messages.IDENTITY.fullmatch(mid):
            fail('federated_attachment_missing',404)
        with service.state.transaction() as connection:
            discard_drafts(connection.application_connection,uid,peer_id,actor_id,mid)
        return {'ok':True}

    @router.get(LOCAL+'/<mid>/<direction>')
    def download(peer_id,actor_id,mid,direction):
        uid = service.local_user()
        service.m.protection.rate(Request(request),'federated-attachment-download',100,subject=uid)
        raw_index = request.args.get('index','0')
        if (direction not in ('in','out') or not re.fullmatch('[0-9]',raw_index)
                or len(request.args.getlist('index'))>1):
            fail('federated_attachment_missing',404)
        index = int(raw_index)

        def access():
            with service.state.transaction() as connection:
                db = messages.authorize(service,connection,uid,peer_id,actor_id)
                row,content = message(db,uid,peer_id,actor_id,mid,direction=='in')
                attachment = attachment_at(content,index)
                file = backing_file(db,row,content,index) if direction=='out' else None
                return attachment,file,service.peer(connection,peer_id)

        attachment,_,_ = access()

        def chunks():
            digest = hashlib.sha256()
            for offset in range(0,attachment['size'],CHUNK):
                current,file,peer = access()
                if current!=attachment:
                    fail('federated_attachment_missing',404)
                size = min(CHUNK,attachment['size']-offset)
                if file:
                    body = b''.join(objects.iter_range(file['object_id'],offset,offset+size-1,attachment['size']))
                else:
                    params = {'actor':uid,'target':actor_id,'message_id':mid,'offset':offset}
                    if index:
                        params['index'] = index
                    result = service.transport.post(peer,PATH,params,int(time.time()))
                    try:
                        raw = result['body']
                        if result.get('index',0)!=index or result['offset']!=offset or not isinstance(raw,str) or len(raw)>((size+2)//3)*4:
                            raise ValueError()
                        body = base64.b64decode(raw,validate=True)
                    except (KeyError,ValueError,TypeError):
                        fail('federated_attachment_unavailable',503)
                if len(body)!=size or access()[0]!=attachment:
                    fail('federated_attachment_unavailable',503)
                digest.update(body)
                if offset+size==attachment['size'] and digest.hexdigest()!=attachment['sha256']:
                    fail('federated_attachment_unavailable',503)
                yield body

        iterator = chunks()
        first = next(iterator)  # Return a regular error before any file bytes are sent.
        def content():
            yield first
            yield from iterator
        return Response(content(),content_type='application/octet-stream',headers={
            'Content-Length':str(attachment['size']), 'Cache-Control':'private, no-store',
            'Content-Disposition':"attachment; filename=\"download\"; filename*=UTF-8''"+quote(attachment['name'],safe=''),
            'Content-Security-Policy':"sandbox; default-src 'none'", 'X-Content-Type-Options':'nosniff',
        })

    @router.post(PATH)
    def incoming():
        data,raw = service.body()
        peer,verified = service.incoming(raw)
        index = data.pop('index',0)
        service.fields(data,('actor','target','message_id','offset'))
        if any(not isinstance(data[key],str) or not messages.IDENTITY.fullmatch(data[key]) for key in ('actor','target')):
            raise FederationError('invalid_fields')
        offset = data['offset']
        if type(index) is not int or not 0<=index<MAX_ATTACHMENTS or type(offset) is not int or offset<0 or offset%CHUNK:
            raise FederationError('invalid_fields')
        service.m.protection.rate(Request(request),'federated-attachment-peer',2500,subject=peer.server_id)
        uid,actor,mid = data['target'],data['actor'],data['message_id']
        def access():
            with service.state.transaction() as connection:
                db = messages.authorize(service,connection,uid,peer.server_id,actor)
                row,content = message(db,uid,peer.server_id,actor,mid,False)
                attachment = attachment_at(content,index)
                if not row['delivered'] or offset>=attachment['size']:
                    fail('federated_attachment_missing',404)
                return backing_file(db,row,content,index)
        file = access()
        body = b''.join(objects.iter_range(file['object_id'],offset,min(offset+CHUNK,file['size'])-1,file['size']))
        if access()['object_id']!=file['object_id']:
            fail('federated_attachment_missing',404)
        result = {'offset':offset,'body':base64.b64encode(body).decode('ascii')}
        if index:
            result['index'] = index
        return service.signed_result(peer,verified,result)
