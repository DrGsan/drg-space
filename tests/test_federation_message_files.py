"""Transfer encrypted chat objects between independent authenticated peers."""
import hashlib
import json
from uuid import uuid4

from app.federation import message_files
from app.file_scopes import file_module_rows
from app.quota import summary
from tests.test_federation_messages import deliver, endpoint, peers
from tests.test_federation_runtime import databases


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
