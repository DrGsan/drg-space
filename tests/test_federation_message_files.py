"""Transfer encrypted chat objects between independent authenticated peers."""
import hashlib
import json
import time
from uuid import uuid4

import pytest

from app.backups import BackupError
from app.federation import message_files, messages
from app.federation.identity import FederationError
from app.file_scopes import file_module_rows
from app.quota import charge, summary
from tests.test_federation_messages import deliver, endpoint, peers
from tests.test_federation_runtime import databases
from tests.test_storage_encryption import backup_service


def upload(node, peer, data, *, mid=None, size=None, name='Поездка.txt', text=''):
    header = json.dumps({'message_id':mid or uuid4().hex,'size':len(data) if size is None else size,
                         'name':name,'text':text}).encode()
    return node.client.post(endpoint(peer)+'/attachments',content_type='application/octet-stream',
                            data=len(header).to_bytes(4,'big')+header+data)


def file_path(peer, identifier, incoming=True):
    return endpoint(peer)+'/attachments/'+identifier+('/in' if incoming else '/out')


def quota(node):
    with node.db.connection() as conn:
        return summary(conn,node.uid)['used_bytes']


def part(node,peer,mid,files,index,data,*,text=''):
    header = json.dumps({'message_id':mid,'text':text,'attachments':files,'index':index},
                        ensure_ascii=False).encode()
    return node.client.post(endpoint(peer)+'/attachments',content_type='application/octet-stream',
                            data=len(header).to_bytes(4,'big')+header+data)


def test_federated_attachment_delivery_and_access(peers):
    sender, recipient = peers
    data = b'drg-fixture'*(message_files.CHUNK//11+1)+b'last'
    recipient_quota, sender_quota = quota(recipient),quota(sender)
    queued = upload(sender,recipient,data)
    assert queued.status_code==200,queued.json
    payload = queued.json
    mid = payload['message_id']
    assert payload['attachment']=={'name':'Поездка.txt','size':len(data),'sha256':hashlib.sha256(data).hexdigest()}
    assert quota(sender)>=sender_quota+len(data)
    assert upload(sender,recipient,data,mid=mid).json==payload
    assert upload(sender,recipient,b'wrong',mid=mid).status_code in (403,409)
    with sender.db.connection() as conn:
        rows = conn.execute('SELECT * FROM files').fetchall()
        assert len(rows)==1 and file_module_rows(conn,rows,sender.uid)==[]
    assert recipient.client.get(file_path(sender,mid)).status_code==404
    assert deliver(sender,recipient,payload).status_code==200
    assert deliver(sender,recipient,payload).status_code==200

    incoming, = recipient.client.get(endpoint(sender)).json['items']
    assert incoming['body']=='' and incoming['attachment']==payload['attachment']
    assert recipient.client.get(endpoint(sender)+'/search?q=Поездка').json['items'][0]['client_id']==mid
    assert recipient.client.get('/api/federation/chats').json['items'][0]['last_message']['body']=='Поездка.txt'
    for who,friend,direction in ((recipient,sender,True),(sender,recipient,False)):
        file = who.client.get(file_path(friend,mid,direction))
        assert file.status_code==200 and file.data==data
        assert file.content_type=='application/octet-stream' and file.headers['Content-Disposition'].startswith('attachment;')
    assert quota(recipient)==recipient_quota
    assert recipient.client.get(file_path(sender,mid,False)).status_code==404
    assert recipient.client.get(file_path(sender,uuid4().hex)).status_code==404

    # Revocation must block access even when the recipient still has the manifest.
    with sender.runtime.state.transaction() as conn:
        conn.execute("UPDATE contacts SET status='blocked' WHERE user_id=?",(sender.uid,))
    assert recipient.client.get(file_path(sender,mid)).status_code==403


def test_attachment_limits_and_local_history_cleanup(peers):
    sender, recipient = peers
    assert upload(sender,recipient,b'x',size=message_files.MAX_ATTACHMENT+1).status_code==413
    assert upload(sender,recipient,b'x',size=2).status_code==422
    with sender.db.connection() as conn:
        conn.execute('UPDATE user_limits SET limit_bytes=used_bytes+10 WHERE user_id=?',(sender.uid,))
    assert upload(sender,recipient,b'x'*20).status_code==413
    with sender.db.connection() as conn:
        assert conn.execute('SELECT COUNT(*) FROM federation_messages').fetchone()[0]==0
        assert conn.execute('SELECT COUNT(*) FROM files').fetchone()[0]==0
        conn.execute('UPDATE user_limits SET limit_bytes=NULL WHERE user_id=?',(sender.uid,))
    payload = upload(sender,recipient,b'remove me').json
    assert deliver(sender,recipient,payload).status_code==200
    assert sender.client.delete(endpoint(recipient)+'/history').status_code==200
    assert recipient.client.get(file_path(sender,payload['message_id'])).status_code==404
    with sender.db.connection() as conn:
        assert conn.execute('SELECT COUNT(*) FROM files').fetchone()[0]==0
        assert conn.execute("SELECT COUNT(*) FROM blob_gc WHERE kind='file'").fetchone()[0]==1


def test_ten_attachments_share_one_queued_message_and_one_delivery(peers,monkeypatch):
    sender,recipient = peers
    before,other_before = quota(sender),quota(recipient)
    mid = uuid4().hex
    data = [bytes([index])*(index+1) for index in range(9)] + [b'x'*(message_files.CHUNK+1)]
    files = [{'name':'same.txt' if i<2 else f'item-{i}.txt','size':len(body)} for i,body in enumerate(data)]
    cost = sum(charge('files',file | {'mime':'application/octet-stream'}) for file in files)
    with sender.db.connection() as conn:
        conn.execute('UPDATE user_limits SET limit_bytes=? WHERE user_id=?',(before+cost,sender.uid))
    for index,body in enumerate(data):
        response = part(sender,recipient,mid,files,index,body)
        assert response.status_code==200,response.json
        if index<9:
            assert response.json=={'pending':True}
            assert sender.client.get(endpoint(recipient)).json['items']==[]
            assert sender.client.get(file_path(recipient,mid,False)).status_code==404
    payload = response.json
    assert payload=={'message_id':mid,'text':'','attachments':[
        file | {'sha256':hashlib.sha256(body).hexdigest()} for file,body in zip(files,data,strict=True)]}
    assert quota(sender)==before+cost
    assert part(sender,recipient,mid,files,9,data[9]).json==payload
    assert part(sender,recipient,mid,files,0,b'!').status_code==409
    assert sender.client.delete(endpoint(recipient)+'/attachments/'+mid).status_code==200
    with sender.db.connection() as conn:
        rows = conn.execute('SELECT * FROM files').fetchall()
        assert len(rows)==10 and file_module_rows(conn,rows,sender.uid)==[]
    assert sender.client.post(endpoint(recipient)+'/queue',json=payload).status_code==403
    assert deliver(sender,recipient,payload | {'attachments':payload['attachments'][::-1]}).status_code==409
    assert recipient.client.get(endpoint(sender)).json['items']==[]
    # A peer must not fetch a queued attachment, even with the correct message and index.
    with pytest.raises(FederationError,match='peer_rejected_404'):
        recipient.service.transport.post(sender.service.identity.descriptor,message_files.PATH,
            {'actor':recipient.uid,'target':sender.uid,'message_id':mid,'index':1,'offset':0},int(time.time()))
    recipient.runtime.stop()
    assert deliver(sender,recipient,payload).status_code==503
    local, = sender.client.get(endpoint(recipient)).json['items']
    assert local['attachments']==payload['attachments'] and local['delivered']==0
    monkeypatch.setenv('FEDERATION_BIND_PORT',str(recipient.port))
    recipient.runtime.refresh()
    assert deliver(sender,recipient,payload).status_code==200
    assert deliver(sender,recipient,payload).status_code==200
    remote, = recipient.client.get(endpoint(sender)).json['items']
    assert remote['attachments']==payload['attachments'] and remote['body']==''
    assert recipient.client.get(endpoint(sender)+'/search?q=ITEM-9').json['items']==[remote]
    chat, = recipient.client.get('/api/federation/chats').json['items']
    assert chat['unread']==1 and 'item-9.txt' in chat['last_message']['body']
    for who,friend,direction in ((recipient,sender,True),(sender,recipient,False)):
        url = file_path(friend,mid,direction)
        for index,body in enumerate(data):
            fetched = who.client.get(url+f'?index={index}')
            assert fetched.status_code==200 and fetched.data==body
        for invalid in ('-1','10','0&index=1','x'):
            assert who.client.get(url+'?index='+invalid).status_code==404
    assert quota(sender)==before+cost and quota(recipient)==other_before
    with sender.runtime.state.transaction() as conn:
        conn.execute("UPDATE contacts SET status='blocked' WHERE user_id=?",(sender.uid,))
    assert recipient.client.get(file_path(sender,mid)+'?index=9').status_code==403
    assert sender.client.get(file_path(recipient,mid,False)+'?index=1').status_code==403


def test_batch_validation_quota_cancellation_and_expiry(peers):
    sender,recipient = peers
    mid = uuid4().hex
    files = [{'name':'first.txt','size':3},{'name':'second.txt','size':3}]
    before = quota(sender)
    assert part(sender,recipient,mid,[],0,b'one').status_code==413
    assert part(sender,recipient,mid,files*5+[files[0]],0,b'one').json['error']=='federated_attachment_count'
    for size in (0,-1,True,message_files.MAX_ATTACHMENT+1):
        invalid = [files[0],files[1] | {'size':size}]
        assert part(sender,recipient,mid,invalid,0,b'one').status_code==413
    assert part(sender,recipient,mid,[files[0],files[1] | {'name':'../bad'}],0,b'one').status_code==403
    for index in (True,-1,1,2):
        assert part(sender,recipient,mid,files,index,b'one').status_code==422
    assert part(sender,recipient,mid,files,0,b'xx').status_code==422
    assert part(sender,recipient,mid,files,0,b'xxxx').status_code==422
    # Every file may reach the per-file limit. Exercise the boundary without a 500 MiB buffer.
    full = [{'name':'data.bin','size':50*1024*1024,'sha256':'f'*64}]*10
    messages.validate_payload({'message_id':mid,'text':'','attachments':full})
    for invalid in ([],full+[full[0]],full[:-1]+[full[0] | {'size':50*1024*1024+1}],full[:-1]+[None]):
        with pytest.raises(FederationError):
            messages.validate_payload({'message_id':mid,'text':'','attachments':invalid})
    with sender.db.connection() as conn:
        conn.execute('UPDATE user_limits SET limit_bytes=used_bytes+120 WHERE user_id=?',(sender.uid,))
    assert part(sender,recipient,mid,files,0,b'one').json['error']=='storage_quota_exceeded'
    with sender.db.connection() as conn:
        assert conn.execute('SELECT COUNT(*) FROM files').fetchone()[0]==0
        conn.execute('UPDATE user_limits SET limit_bytes=NULL WHERE user_id=?',(sender.uid,))
    assert part(sender,recipient,mid,files,0,b'one').json=={'pending':True}
    used = quota(sender)
    assert used>before
    assert part(sender,recipient,mid,files,0,b'one').json=={'pending':True}
    assert quota(sender)==used
    assert part(sender,recipient,mid,files,0,b'two').status_code==409
    assert part(sender,recipient,mid,files,1,b'two',text='changed').status_code==409
    assert part(sender,recipient,mid,files[::-1],1,b'two').status_code==409
    with sender.db.connection() as conn:
        conn.execute('UPDATE user_limits SET limit_bytes=used_bytes WHERE user_id=?',(sender.uid,))
    assert part(sender,recipient,mid,files,1,b'two').status_code==413
    assert sender.client.get(endpoint(recipient)).json['items']==[]
    assert sender.client.delete(endpoint(recipient)+'/attachments/'+mid).status_code==200
    assert quota(sender)==before
    with sender.db.connection() as conn:
        conn.execute('UPDATE user_limits SET limit_bytes=NULL WHERE user_id=?',(sender.uid,))
    assert part(sender,recipient,mid,files,0,b'one').json=={'pending':True}
    with sender.db.connection() as conn:
        message_files.purge(conn,int(time.time())+message_files.DRAFT_SECONDS)
        assert conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]==0
        assert conn.execute("SELECT COUNT(*) FROM blob_gc WHERE kind='file'").fetchone()[0]==2
    assert part(sender,recipient,mid,files,1,b'two').status_code==422
    assert quota(sender)==before


def test_batch_snapshot_and_history_cleanup(peers,databases):
    sender,recipient = peers
    with sender.db.connection() as conn:
        settings = {'modules':{'chat':True},'_two_factor_disabled':True}
        conn.execute('UPDATE users SET settings=? WHERE id=?',(json.dumps(settings),sender.uid))
    files = [{'name':'a.txt','size':3},{'name':'b.txt','size':3}]
    mid,queued,draft = (uuid4().hex for _ in range(3))
    before = quota(sender)
    for identifier in (mid,queued,draft):
        assert part(sender,recipient,identifier,files,0,b'one',text='caption').status_code==200
        if identifier!=draft:
            response = part(sender,recipient,identifier,files,1,b'two',text='caption')
            assert response.status_code==200
            if identifier==mid:
                assert deliver(sender,recipient,response.json).status_code==200
    assert deliver(sender,recipient,upload(sender,recipient,b'legacy').json).status_code==200
    service = backup_service(sender.db)
    service.now = lambda:int(time.time())
    with service.temp() as stage:
        metadata = service.snapshot(stage)
        assert len(metadata['objects'])==3
        service.validate_database(stage,metadata)
        invalid = metadata | {'objects':[item | {'sha256':'0'*64} for item in metadata['objects']]}
        with pytest.raises(BackupError):
            service.validate_database(stage,invalid)
        archive = service.encrypt(stage,metadata,'Synthetic-password-123').read_bytes()
    destination = backup_service(databases())
    with destination.temp() as stage:
        metadata = destination.prepare(archive,'Synthetic-password-123',stage)
        destination.restore(stage,metadata)
    with destination.db() as conn:
        assert conn.execute('SELECT COUNT(*) FROM federation_messages').fetchone()[0]==2
        row = conn.execute('SELECT * FROM federation_messages WHERE client_id=?',(mid,)).fetchone()
        assert messages.present(row)['body']=='caption'
        for index,content in enumerate((b'one',b'two')):
            fid = message_files.file_id(row,index)
            stored = conn.execute('SELECT object_id FROM files WHERE id=?',(fid,)).fetchone()
            assert destination.objects.read(stored['object_id'],3)==content
    assert sender.client.delete(endpoint(recipient)+'/history').status_code==200
    assert recipient.client.get(file_path(sender,mid)+'?index=1').status_code==404
    with sender.db.connection() as conn:
        assert conn.execute('SELECT COUNT(*) FROM files').fetchone()[0]==0
        assert conn.execute("SELECT COUNT(*) FROM blob_gc WHERE kind='file'").fetchone()[0]==6
    assert quota(sender)==before
