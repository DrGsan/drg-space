"""Transfer a file attached to one authorized federated chat message."""
import base64
import hashlib
import json
import re
import secrets
import time
from contextlib import suppress
from urllib.parse import quote

from flask import Response, request

from app.chat_storage import FEDERATED_FILE_PREFIX, MAX_ATTACHMENT, retire
from app.file_store import CHUNK, file_store
from app.http import HTTPError, Request
from app.modules.files import filename
from app.quota import summary

from . import chat_preferences, messages
from .identity import FederationError

PATH = '/_drg/federation/v1/chats/attachment'
LOCAL = '/api/federation/chats/<peer_id>/<actor_id>/attachments'
HEADER_LIMIT = 25600
DIGEST = re.compile('[a-f0-9]{64}')


def fail(code, status):
    error = FederationError(code)
    error.status_code = status
    raise error


def validate_attachment(value):
    if not isinstance(value,dict) or set(value)!={'name','size','sha256'} or not isinstance(value['sha256'],str) or not DIGEST.fullmatch(value['sha256']):
        raise FederationError('federated_message_invalid')
    try:
        if filename(value['name'])!=value['name']:
            raise ValueError()
        value['name'].encode('utf-8')
    except (HTTPError,ValueError):
        raise FederationError('federated_message_invalid') from None
    if type(value['size']) is not int or not 1<=value['size']<=MAX_ATTACHMENT:
        fail('federated_attachment_size',413)


def file_id(row):
    return FEDERATED_FILE_PREFIX+str(row['id'])


def message(db, uid, peer, actor, mid, incoming):
    if not isinstance(mid,str) or not messages.IDENTITY.fullmatch(mid):
        fail('federated_attachment_missing',404)
    since = chat_preferences.history_cutoff(chat_preferences.read(db,uid,peer,actor),int(time.time()))
    row = db.execute('SELECT id,body,delivered FROM federation_messages WHERE owner_id=? AND peer_id=? AND actor_id=? '
                     'AND incoming=? AND client_id=? AND created>?',(uid,peer,actor,int(incoming),mid,since)).fetchone()
    content = messages.decode(row['body']) if row else {}
    if 'attachment' not in content:
        fail('federated_attachment_missing',404)
    return row,content


def backing_file(db, uid, row, attachment):
    file = db.execute("SELECT id,object_id,name,size FROM files WHERE id=? AND user_id=? AND kind='file' AND deleted IS NULL",
                      (file_id(row),uid)).fetchone()
    if not file or file['size']!=attachment['size'] or file['name']!=attachment['name'] or not file['object_id']:
        fail('federated_attachment_missing',404)
    return file


def outgoing_attachment(db,uid,peer,actor,payload):
    row,content = message(db,uid,peer,actor,payload['message_id'],False)
    if payload['attachment']!=content['attachment'] or payload['text']!=content['text']:
        fail('federated_message_conflict',409)
    return backing_file(db,uid,row,content['attachment'])


def purge(db, stamp, uid=None, *, snapshot=False):
    # Keep ordinary file storage, backups, quota and object reclamation shared.
    query = ("SELECT f.id,f.object_id FROM files f WHERE f.id LIKE ? "
             "AND NOT EXISTS (SELECT 1 FROM federation_messages m WHERE m.owner_id=f.user_id "
             "AND m.incoming=0 AND f.id=? || CAST(m.id AS TEXT))")
    if uid:
        query += ' AND f.user_id=?'
    parameters = (FEDERATED_FILE_PREFIX+'%',FEDERATED_FILE_PREFIX)
    if uid:
        parameters += (uid,)
    for row in db.execute(query,parameters).fetchall():
        if snapshot:
            db.execute('DELETE FROM files WHERE id=?',(row['id'],))
        else:
            retire(db,row,stamp)


def upload_header():
    if request.mimetype!='application/octet-stream' or request.headers.get('Content-Encoding'):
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
        if not isinstance(data,dict) or set(data)!={'message_id','text','name','size'}:
            raise ValueError()
        payload = {'message_id':data['message_id'],'text':data['text'],
                   'attachment':{'name':data['name'],'size':data['size'],'sha256':'0'*64}}
        messages.validate_payload(payload)
    except (ValueError,TypeError) as error:
        if isinstance(error,FederationError):
            raise
        fail('federated_message_invalid',422)
    if request.content_length is not None and request.content_length!=4+length+data['size']:
        fail('federated_attachment_incomplete',422)
    return payload


def install(service):
    router = service.router
    objects = file_store(service.m.db,service.m.DATA)

    @router.post(LOCAL)
    def upload(peer_id,actor_id):
        uid = service.local_user()
        service.m.protection.rate(Request(request),'federated-attachment-upload',30,subject=uid)
        payload = upload_header()
        attachment = payload['attachment']
        size = attachment['size']
        with service.state.transaction() as connection:
            db = messages.authorize(service,connection,uid,peer_id,actor_id)
            existing = db.execute('SELECT id FROM federation_messages WHERE owner_id=? AND peer_id=? AND actor_id=? '
                                  'AND incoming=0 AND client_id=?',(uid,peer_id,actor_id,payload['message_id'])).fetchone()
            quota = summary(db,uid)
            if not existing and quota['limit_bytes'] is not None and quota['used_bytes']+size>quota['limit_bytes']:
                fail('storage_quota_exceeded',413)
        object_id = secrets.token_hex(16)
        writer = objects.writer(object_id,new_object=True)
        keep = False
        try:
            remaining = size
            while remaining:
                body = request.stream.read(min(CHUNK,remaining))
                if not body:
                    fail('federated_attachment_incomplete',422)
                writer.write(body)
                remaining -= len(body)
            if request.stream.read(1):
                fail('federated_attachment_incomplete',422)
            written,attachment['sha256'] = writer.finish()
            if written!=size:
                fail('federated_attachment_incomplete',422)
            with service.state.transaction() as connection:
                db = messages.authorize(service,connection,uid,peer_id,actor_id)
                messages.save_message(db,uid,peer_id,actor_id,payload,incoming=False)
                row,_ = message(db,uid,peer_id,actor_id,payload['message_id'],False)
                stamp = int(time.time())
                inserted = db.execute('INSERT INTO files(id,user_id,kind,name,mime,size,object_id,created,updated) '
                                      'VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO NOTHING',
                                      (file_id(row),uid,'file',attachment['name'],'application/octet-stream',size,object_id,stamp,stamp))
                stored = inserted.rowcount==1
            keep = stored
            return payload
        finally:
            if not keep:
                with suppress(Exception):
                    writer.abort()

    @router.get(LOCAL+'/<mid>/<direction>')
    def download(peer_id,actor_id,mid,direction):
        uid = service.local_user()
        service.m.protection.rate(Request(request),'federated-attachment-download',100,subject=uid)
        if direction not in ('in','out'):
            fail('federated_attachment_missing',404)

        def access():
            with service.state.transaction() as connection:
                db = messages.authorize(service,connection,uid,peer_id,actor_id)
                row,content = message(db,uid,peer_id,actor_id,mid,direction=='in')
                file = backing_file(db,uid,row,content['attachment']) if direction=='out' else None
                return content['attachment'],file,service.peer(connection,peer_id)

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
                    result = service.transport.post(peer,PATH,{'actor':uid,'target':actor_id,'message_id':mid,'offset':offset},int(time.time()))
                    try:
                        raw = result['body']
                        if result['offset']!=offset or not isinstance(raw,str) or len(raw)>((size+2)//3)*4:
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
        service.fields(data,('actor','target','message_id','offset'))
        if any(not isinstance(data[key],str) or not messages.IDENTITY.fullmatch(data[key]) for key in ('actor','target')):
            raise FederationError('invalid_fields')
        offset = data['offset']
        if type(offset) is not int or offset<0 or offset%CHUNK:
            raise FederationError('invalid_fields')
        service.m.protection.rate(Request(request),'federated-attachment-peer',2500,subject=peer.server_id)
        uid,actor,mid = data['target'],data['actor'],data['message_id']
        def access():
            with service.state.transaction() as connection:
                db = messages.authorize(service,connection,uid,peer.server_id,actor)
                row,content = message(db,uid,peer.server_id,actor,mid,False)
                attachment = content['attachment']
                if not row['delivered'] or offset>=attachment['size']:
                    fail('federated_attachment_missing',404)
                return backing_file(db,uid,row,attachment)
        file = access()
        body = b''.join(objects.iter_range(file['object_id'],offset,min(offset+CHUNK,file['size'])-1,file['size']))
        if access()['object_id']!=file['object_id']:
            fail('federated_attachment_missing',404)
        return service.signed_result(peer,verified,{'offset':offset,'body':base64.b64encode(body).decode('ascii')})
