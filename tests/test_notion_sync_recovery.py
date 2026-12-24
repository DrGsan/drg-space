import copy
import json
import os
import subprocess
import sys
import pytest
from tests.test_security import reset
from tests.test_notion_sync_service import ROOT,rt,initialized,imported,paragraph
from app.notion_sync.state import enqueue
from app import main as m
from app.notion_sync.client import NotionError
from app.notion_sync.recovery import review,resolve


def conflict(*, queued=True):
    c,s,p,service,stamp=initialized()
    p.blocks[ROOT]=[paragraph('Initial version')]
    rid,mapping=imported(service,s)
    nid=mapping[ROOT]
    note=c.get('/api/notes/'+nid).json()
    blocks=copy.deepcopy(note['blocks'])
    blocks[0].setdefault('props',{})['textColor']='red'
    blocks[0]['content'][0]['text']='My local version'
    with m.db() as db:
        db.execute("UPDATE notion_roots SET mode='duplex' WHERE id=?",(rid,))
        db.execute('UPDATE notes SET body=?,blocks=?,version=version+1 WHERE id=?',('My local version',json.dumps(blocks),nid))
        if queued:enqueue(db,rid,ROOT,'push',int(stamp[0]))
    p.blocks[ROOT][0]['paragraph']['rich_text']=rt('Their source version')
    before=len(p.requests)
    service.retire_outbound()
    assert len(p.requests)==before
    assert not service.work_once()
    state=service.status(s['user_id'])['roots'][0]
    assert state['status']=='conflict' and state['mode']=='pull'
    with m.db() as db:
        assert db.execute("SELECT COUNT(*) FROM notion_jobs WHERE direction='push'").fetchone()[0]==0
    return c,s,p,service,stamp,rid,mapping


def request(value,direction='pull',keep=True):
    return {key:value[key] for key in ('note_id','version','note_version','local_hash')}|{'review_hash':value['hash'],'direction':direction,'keep_copy':keep}


@pytest.mark.parametrize('webhook',['','webhook-test'])
def test_restored_legacy_conflict_stays_local_across_restart(webhook):
    from tests.test_admin import backup,headers
    from tests.test_notion_sync_connections import legacy_write_grant
    c,s,provider,service,stamp,rid,mapping=conflict()
    nid=mapping[ROOT]
    with m.db() as db:
        legacy_write_grant(db,s['user_id'],rid)
        db.execute("UPDATE notion_roots SET mode='duplex' WHERE id=?",(rid,))
        db.execute("UPDATE notion_pages SET writable=1 WHERE root_id=?",(rid,))
        enqueue(db,rid,ROOT,'push',int(stamp[0]))
    archive=backup(c)
    with m.db() as db:
        db.execute("UPDATE notes SET body='After backup' WHERE id=?",(nid,))
    restored=c.post('/api/admin/backups/restore',content=archive,headers=headers())
    assert restored.status_code==200,restored.text
    # Import the app again against the restored test database, with a closed transport.
    env=dict(os.environ,NOTION_SYNC_ENABLED='true',NOTION_OAUTH_CLIENT_ID='read-app',
             NOTION_OAUTH_CLIENT_SECRET='fixture',NOTION_WEBHOOK_READ_SECRET=webhook,
             NOTION_OAUTH_REDIRECT_URI='https://site.example/callback')
    subprocess.run([sys.executable,'-c',"""
from app.main import notion_sync_service as sync
from app.notion_sync.events import receive
import hashlib,hmac,httpx,json
def unexpected(req):
    raise AssertionError('unexpected provider call')
sync.connections.transport=httpx.MockTransport(unexpected)
assert sync.config.configured
if sync.config.read_webhook_secret:
    event=json.dumps({'id':'after-restore','workspace_id':'workspace','type':'page.content_updated',
                      'entity':{'type':'page','id':'11111111-1111-4111-8111-111111111111'}}).encode()
    receive(sync,'read',event,'sha256='+hmac.new(b'webhook-test',event,hashlib.sha256).hexdigest())
assert not sync.work_once()
"""],check=True,env=env,timeout=45)
    with m.db() as db:
        assert db.execute('SELECT status FROM notion_connections WHERE id=?',('read',)).fetchone()[0]=='paused'
        root=db.execute('SELECT mode,status,version FROM notion_roots WHERE id=?',(rid,)).fetchone()
        assert root[:2]==('pull','paused')
        assert not db.execute('SELECT 1 FROM notion_jobs WHERE root_id=?',(rid,)).fetchone()
    before=len(provider.requests)
    with pytest.raises(NotionError,match='notionConnectionPaused'):
        service.connections.client('legacy')
    service.action(s['user_id'],rid,'disconnect',root['version'])
    with m.db() as db:
        note=db.execute('SELECT * FROM notes WHERE id=?',(nid,)).fetchone()
        assert note['body']=='My local version' and json.loads(note['blocks'])[0]['props']['textColor']=='red'
    assert len(provider.requests)==before


@pytest.mark.parametrize('queued',[False,True])
@pytest.mark.parametrize('keep',[False,True])
def test_upgrade_and_recovery_keep_local_edits_without_duplicate_retries(queued,keep):
    c,s,p,service,stamp,rid,mapping=conflict(queued=queued)
    version=service.status(s['user_id'])['roots'][0]['version']
    service.retire_outbound()
    assert service.status(s['user_id'])['roots'][0]['version']==version
    value=review(service,s['user_id'],rid);assert value['can_push'] is False
    payload=request(value,keep=keep)
    result=resolve(service,s['user_id'],rid,payload)
    assert resolve(service,s['user_id'],rid,payload)==result
    text='Their source version'
    assert c.get('/api/notes/'+mapping[ROOT]).json()['blocks'][0]['content'][0]['text']==text
    assert p.blocks[ROOT][0]['paragraph']['rich_text'][0]['text']['content']==text
    state=service.status(s['user_id'])['roots'][0]
    assert state['mode']=='pull' and state['status']=='active'
    with m.db() as db:
        assert not db.execute('SELECT 1 FROM notion_jobs WHERE root_id=?',(rid,)).fetchone()
        assert db.execute('SELECT COUNT(*) FROM notes').fetchone()[0]==1+keep
    if keep:
        saved=c.get('/api/notes/'+result['independent_copy']).json()
        assert saved.get('notion_sync') is None and saved['blocks'][0]['props']['textColor']=='red'
        assert saved['blocks'][0]['content'][0]['text']=='My local version'
    else:assert result['independent_copy'] is None


@pytest.mark.parametrize('change',['source','local','root','role','grant'])
def test_review_is_not_authorization_and_rechecks_every_version_and_access(change):
    c,s,p,service,stamp,rid,mapping=conflict()
    value=review(service,s['user_id'],rid)
    with m.db() as db:
        if change=='source':p.blocks[ROOT][0]['paragraph']['rich_text']=rt('Newer source')
        elif change=='local':db.execute('UPDATE notes SET body=?,version=version+1 WHERE id=?',('Another local edit',mapping[ROOT]))
        elif change=='root':db.execute('UPDATE notion_roots SET version=version+1 WHERE id=?',(rid,))
        elif change=='role':db.execute("UPDATE users SET role='admin' WHERE id=?",(s['user_id'],))
        elif change=='grant':db.execute("UPDATE notion_connections SET status='reauthorize' WHERE id='read'")
    with pytest.raises(NotionError):resolve(service,s['user_id'],rid,request(value))
    with m.db() as db:assert db.execute('SELECT COUNT(*) FROM notes').fetchone()[0]==1


def test_read_only_recovery_never_sends_to_notion_even_when_forged():
    c,s,p,service,stamp,rid,mapping=conflict()
    with m.db() as db:db.execute("UPDATE notion_roots SET mode='pull' WHERE id=?",(rid,))
    value=review(service,s['user_id'],rid)
    assert value['can_push'] is False
    with pytest.raises(NotionError,match='notionWriteForbidden'):resolve(service,s['user_id'],rid,request(value,'push'))
    resolve(service,s['user_id'],rid,request(value,'pull',False))
    assert all(method != 'PATCH' for method,_ in p.requests) and service.status(s['user_id'])['roots'][0]['mode']=='pull'


def test_recovery_does_not_acknowledge_or_discard_local_text_when_incoming_file_preparation_fails(monkeypatch):
    from app.notion_sync.assets import PreparedAssets
    c,s,p,service,stamp,rid,mapping=conflict();value=review(service,s['user_id'],rid)
    with m.db() as db:before=db.execute('SELECT payload FROM notion_pages WHERE note_id=?',(mapping[ROOT],)).fetchone()[0]
    def fail(*args):raise NotionError('notionAssetUnavailable',503)
    monkeypatch.setattr(PreparedAssets,'prepare',fail)
    with pytest.raises(NotionError):resolve(service,s['user_id'],rid,request(value,'pull',False))
    with m.db() as db:assert db.execute('SELECT payload FROM notion_pages WHERE note_id=?',(mapping[ROOT],)).fetchone()[0]==before
    assert c.get('/api/notes/'+mapping[ROOT]).json()['blocks'][0]['content'][0]['text']=='My local version'


def test_copy_and_review_do_not_touch_another_pages_failure():
    from app.notion_sync.state import enqueue
    c,s,p,service,stamp,rid,mapping=conflict()
    with m.db() as db:
        enqueue(db,rid,'22222222-2222-2222-2222-222222222222','pull',stamp[0])
        db.execute("UPDATE notion_jobs SET error='notionSourceUnavailable' WHERE entity_id='22222222-2222-2222-2222-222222222222'")
    value=review(service,s['user_id'],rid);resolve(service,s['user_id'],rid,request(value,'pull',False))
    state=service.status(s['user_id'])['roots'][0]
    assert state['status']=='paused' and state['error']=='notionSourceUnavailable'


def test_api_requires_owner_strict_checkbox_and_versioned_review(monkeypatch):
    c,s,p,service,stamp,rid,mapping=conflict();value=review(service,s['user_id'],rid)
    url='/api/account/notion-sync/roots/'+rid+'/recovery'
    monkeypatch.setattr(m.notion_sync_service,'config',service.config)
    monkeypatch.setattr(m.notion_sync_service,'connections',service.connections)
    assert c.get(url).status_code==200
    assert c.post(url,json=request(value)|{'keep_copy':'false'}).status_code==422
    assert c.post(url,json=request(value,'push')).status_code==403
    assert c.post(url,json=request(value)|{'direction':'force'}).status_code==422
    assert c.post(url.removesuffix('recovery')+'experimental',json={'enabled':True,'version':value['version']}).status_code==410
    with m.db() as db:db.execute("UPDATE users SET role='admin' WHERE id=?",(s['user_id'],))
    assert c.get(url).status_code==403 and c.post(url,json=request(value)).status_code==403
    assert all(method != 'PATCH' for method,_ in p.requests)


def test_large_recovery_chooser_uses_constant_sql_and_reads_only_selected_source(monkeypatch):
    from app.database import Connection
    from app.notion_sync.recovery import context
    c,s,p,service,stamp,rid,mapping=conflict()
    with m.db() as db:
        payload=db.execute('SELECT payload FROM notion_pages WHERE root_id=?',(rid,)).fetchone()[0]
        for index in range(200):
            nid=f'copy-{index:011d}';source=f'{index:08d}-1234-4567-8901-123456789012'
            db.execute('INSERT INTO notes(id,user_id,title,body,blocks,created,updated) VALUES(?,?,?,?,?,?,?)',(nid,s['user_id'],'Large catalog '+str(index),'Unrelated private body','[]',stamp[0],stamp[0]))
            db.execute("INSERT INTO notion_pages(id,user_id,root_id,notion_id,note_id,status,payload,updated) VALUES(?,?,?,?,?,'active',?,?)",('link-'+str(index),s['user_id'],rid,source,nid,payload,stamp[0]))
    queries=[];execute=Connection._execute
    def counted(connection,sql,parameters=()):queries.append(sql);return execute(connection,sql,parameters)
    monkeypatch.setattr(Connection,'_execute',counted)
    result=context(service,s['user_id'],rid);assert len(result[-1])==201
    assert len(queries)<=8
    before=len(p.requests);value=review(service,s['user_id'],rid)
    assert value['note_id']==mapping[ROOT]
    assert len(p.requests)-before<=4
    assert all(method != 'PATCH' for method,_ in p.requests)
