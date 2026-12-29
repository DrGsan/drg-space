"""Durable private inbox, session alerts and relationship-scoped presence."""
from app.i18n import message as localized_message
import asyncio
import hashlib
from itertools import batched
import json
import secrets
import time
from contextlib import suppress
from types import SimpleNamespace
from app.http import Router,Request,WebSocket,WebSocketDisconnect,HTTPError,Query
from pydantic import BaseModel,ConfigDict
from app.redis_cache import CACHE_SECONDS
from app.storage import blocking

RETENTION=7*86400
CHAT_ACTIVITY_TTL=30
INBOX_WAKE_DELAY=0.35
class NotificationPreferences(BaseModel):
    model_config=ConfigDict(extra='forbid')
    sound:bool=True
    popups:bool=True

def notify(c,uid,kind,payload,stamp):
    if not c.execute('SELECT 1 FROM users WHERE id=?',(uid,)).fetchone():return
    from app.chat_notifications import muted
    silent=kind in ('message','family_message') and muted(c,uid,payload.get('space_id'),stamp)
    if silent:payload={**payload,'silent':True}
    cursor=c.execute('INSERT INTO notifications(user_id,kind,payload,created) VALUES(?,?,?,?)',(uid,kind,json.dumps(payload,ensure_ascii=False),stamp))
    if kind in ('message','family_message','federation_message','call','security','family_export_ready') and not silent:
        from app.web_push import enqueue
        enqueue(c,uid,cursor.lastrowid,stamp)
    c.execute('DELETE FROM notifications WHERE user_id=? AND id NOT IN (SELECT id FROM notifications WHERE user_id=? ORDER BY id DESC LIMIT 1000)',(uid,uid))
    return cursor.lastrowid

def connected(c,a,b,stamp=None):
    stamp=stamp if stamp is not None else int(time.time())
    return a==b or bool(c.execute('SELECT 1 FROM space_members a JOIN space_members b ON b.space_id=a.space_id WHERE a.user_id=? AND b.user_id=?',(a,b)).fetchone()) or bool(c.execute('SELECT 1 FROM social_requests WHERE expires>? AND ((sender_id=? AND recipient_id=?) OR (sender_id=? AND recipient_id=?))',(stamp,a,b,b,a)).fetchone())

def actor(c,uid,stamp,*,include_history=False):
    return actors(c,[uid],stamp,include_history=include_history)[0]


def actors(c,uids,stamp,*,include_history=False):
    """Load each profile once, retaining the requested order and missing users."""
    uids = list(uids)
    result = {}
    for batch in batched(dict.fromkeys(uids),200):
        marks = ','.join('?' for _ in batch)
        rows = c.execute(
            'SELECT u.id,u.login,u.settings,p.last_seen FROM users u '
            'LEFT JOIN user_presence p ON p.user_id=u.id WHERE u.id IN ('+marks+')',batch
        ).fetchall()
        active = set()
        if any(row['last_seen'] is not None and row['last_seen']>stamp-90 for row in rows):
            active = {row[0] for row in c.execute(
                "SELECT DISTINCT s.user_id FROM session_presence p JOIN sessions s ON s.token=p.session_token "
                "WHERE s.user_id IN ("+marks+") AND s.stage='full' AND s.expires>? AND p.last_seen>?",
                (*batch,stamp,stamp-90))}
        for row in rows:
            uid,seen = row['id'],row['last_seen']
            profile = json.loads(row['settings']).get('profile',{})
            aid = profile.get('avatar_id') or profile.get('avatar_preset')
            result[uid] = {
                'id':uid,'login':row['login'],'display_name':profile.get('display_name') or '',
                'avatar_preset':profile.get('avatar_preset'),'avatar_url':f'/api/users/{uid}/avatar?v={aid}' if aid else None,
                'online':seen is not None and seen>stamp-90 and uid in active,
                'last_seen':seen if seen is not None and (include_history or seen>stamp-86400) else None,
            }
    return [result.get(uid,{'id':uid,'login':'Удалённый пользователь','avatar_url':None,'online':False,'last_seen':None}) for uid in uids]


def live_messages(c, ids, stamp):
    """The inbox and read receipts must agree about expired and deleted messages."""
    from app.chat_storage import cutoff
    for batch in batched(ids,256):
        marks = ','.join('?' for _ in batch)
        yield from c.execute('SELECT id,space_id,created,expires FROM messages WHERE id IN ('+marks+') '
                             'AND created>? AND (expires=0 OR expires>?)',(*batch,cutoff(stamp),stamp))


def mark_chat_read(c, uid, sid, through, stamp):
    # The payload is encrypted. Narrow the candidates before looking up live messages.
    candidates = {}
    for row in c.execute("SELECT id,payload FROM notifications WHERE user_id=? AND kind='message' "
                         "AND read=0 AND created>?",(uid,stamp-RETENTION)):
        raw = row['payload']
        # A plain JSON string must contain the room ID verbatim. Escapes can
        # spell the same ID differently, and preview text alone is never proof.
        if sid not in raw and '\\' not in raw:
            continue
        payload = json.loads(raw)
        if not isinstance(payload,dict) or payload.get('space_id')!=sid:
            continue
        mid = payload.get('message_id')
        if type(mid) is int and 0<mid<=through:
            candidates.setdefault(mid,[]).append(row['id'])
    ids = [nid for message in live_messages(c,candidates,stamp) if message['space_id']==sid
           for nid in candidates[message['id']]]
    changed = 0
    for batch in batched(ids,256):
        marks = ','.join('?' for _ in batch)
        changed += c.execute("UPDATE notifications SET read=1 WHERE user_id=? AND kind='message' "
                             "AND read=0 AND id IN ("+marks+")",(uid,*batch)).rowcount
    return changed


class InboxView:
    """One transaction's access snapshot; counting never builds UI previews."""
    def __init__(self,c,uid,stamp,members=None):
        self.c,self.uid,self.stamp=c,uid,stamp
        self.members=members if members is not None else {r[0] for r in c.execute('SELECT space_id FROM space_members WHERE user_id=?',(uid,))}
        self.user=c.execute('SELECT role,settings FROM users WHERE id=?',(uid,)).fetchone()
        self.settings=json.loads(self.user['settings']) if self.user else {}
        self.messages={};self.pending={};self.notes={};self.list_notices={}
        self.next_expiry=stamp+30

    def permitted_rows(self,rows):
        """Parse each payload once. Only look up rooms the viewer belongs to."""
        from app.chat_storage import cutoff
        from app.workspace_lifecycle import DELETE_PREFIX
        decoded=[]
        rooms=set()
        for row in rows:
            data=json.loads(row['payload'])
            if row['kind'] in ('message','call'):
                sid=data.get('space_id')
                if sid not in self.members:continue
                if sid not in self.pending:rooms.add(sid)
            decoded.append((row,data))
        for batch in batched(rooms,256):
            keys=tuple(DELETE_PREFIX+sid for sid in batch)
            marks=','.join('?' for _ in keys)
            self.pending.update(dict.fromkeys(batch))
            for key,value in self.c.execute('SELECT key,value FROM app_settings WHERE key IN ('+marks+')',keys):
                self.pending[key[len(DELETE_PREFIX):]]=json.loads(value)
        ids=set()
        for row,data in decoded:
            if row['kind']!='message' or self.pending[data['space_id']]:continue
            mid=data.get('message_id')
            if type(mid) is int and mid not in self.messages:ids.add(mid)
        if ids:
            self.messages.update(dict.fromkeys(ids))
            near_cutoff=cutoff(self.stamp+CACHE_SECONDS)
            for message in live_messages(self.c,ids,self.stamp):
                self.messages[message['id']]=message
                if message['created']<=near_cutoff:self.next_expiry=min(self.next_expiry,self.stamp+1)
        for row,data in decoded:
            if self.permitted(row,data):yield row,data

    def permitted(self,row,data):
        c,uid,stamp=self.c,self.uid,self.stamp
        kind=row['kind'];sid=data.get('space_id')
        if kind in ('tracker','tracker_invitation'):
            from app.tracker import role,project_row
            try:
                project=project_row(c,data.get('project_id',''))
                if not role(c,project,uid,pending=kind=='tracker_invitation'):return False
                from app.tracker_issue_lifecycle import visible
                if kind=='tracker' and not c.execute('SELECT 1 FROM tracker_issues i WHERE i.id=? AND i.project_id=? AND '+visible('i'),(data.get('issue_id',''),project['id'])).fetchone():return False
            except HTTPError:return False
        if kind=='security' and (not self.user or self.user['role']!='owner'):return False
        if kind=='family_export_ready':
            from app.modules.family_export_events import notice_access
            if not self.user or not notice_access(c,uid,data,stamp,user=self.user):return False
            self.next_expiry=min(self.next_expiry,data['expires'])
        if kind=='family_message':
            from app.modules.family_photo_events import notice_access
            if not self.user or not notice_access(c,uid,data,user=self.user,settings=self.settings):return False
        if kind=='federation_message':
            from app.federation.messages import notice_message
            if not notice_message(c,uid,data,stamp):return False
        if kind=='federated_task_invitation':
            from app.federation.task_list_notices import visible
            key = tuple(data.get(field,'') for field in ('peer_id','sender_id','invitation_id','list_id'))
            if not all(isinstance(value,str) for value in key):return False
            if key not in self.list_notices:self.list_notices[key]=visible(c,uid,data,stamp,self.settings)
            notice=self.list_notices[key]
            if not notice:return False
            self.next_expiry=min(self.next_expiry,notice[0]['expires'])
        if kind in ('message','call') and (sid not in self.members or self.pending[sid]):return False
        if kind=='message':
            mid=data.get('message_id')
            if type(mid) is not int:return False
            message=self.messages.get(mid)
            if not message or message['space_id']!=sid:return False
            if message['expires']:self.next_expiry=min(self.next_expiry,message['expires'])
        if kind=='mention':
            nid=data.get('note_id')
            if nid not in self.notes:
                from app.modules.social import note_access
                try:
                    note_access(c,nid,uid,lambda code,msg:(_ for _ in ()).throw(HTTPError(code,msg)))
                    self.notes[nid]=True
                except HTTPError:self.notes[nid]=False
            if not self.notes[nid]:return False
        self.next_expiry=min(self.next_expiry,row['created']+RETENTION)
        return True

    def render_page(self,rows):
        permitted=list(self.permitted_rows(rows))
        ids={data['actor_id'] for _,data in permitted if data.get('actor_id')}
        profiles={profile['id']:profile for profile in actors(self.c,ids,self.stamp)}
        return [self.render(row,data,profiles) for row,data in permitted]

    def render(self,row,data,profiles):
        item=dict(row);item['payload']=data
        if data.get('preview') and data.get('space_id') and '@' in data['preview']:
            from app.people_names import mention_text,names
            if names(self.settings):data['preview']=mention_text(self.c,self.uid,data['space_id'],data['preview'])
        if data.get('actor_id'):
            data['actor_profile']=profiles[data['actor_id']]
        if row['kind']=='message':
            expiry=self.messages[data['message_id']]['expires']
            if expiry:item['expires']=expiry
        if row['kind']=='invitation':
            data['pending']=bool(self.c.execute('SELECT 1 FROM social_requests WHERE id=? AND recipient_id=?',(data.get('request_id'),self.uid)).fetchone())
        if row['kind']=='task_invitation':
            from app.task_invitations import get
            invitation=get(self.c,data.get('list_id',''),data.get('invitation_id',''),self.stamp)
            data['pending']=bool(invitation and invitation['recipient_id']==self.uid)
        if row['kind']=='federated_task_invitation':
            from app.federation.task_lists import person
            notice,origin=self.list_notices[tuple(data[key] for key in ('peer_id','sender_id','invitation_id','list_id'))]
            data.update(pending=notice['status']=='pending',origin=origin,
                        actor_profile=person(self.c,self.uid,data['peer_id'],data['sender_id'],origin))
            item['expires']=notice['expires']
        if row['kind']=='tracker_invitation':
            data['pending']=bool(self.c.execute("SELECT 1 FROM tracker_members WHERE project_id=? AND actor_id=? AND peer_id='' AND state='pending'",(data.get('project_id',''),self.uid)).fetchone())
        from app.chat_notifications import mute_until
        sid=data.get('space_id')
        item['silent']=row['kind'] in ('message','family_message') and (data.get('silent') is True or isinstance(sid,str) and bool(mute_until(self.settings,sid,self.stamp)))
        item['read']=bool(item['read'])
        return item


    def counter_lookup(self):
        cache=getattr(getattr(self.c,'backend',None),'redis_cache',None)
        if not cache or self.c.realtime_dirty:return None,None
        scope=hashlib.sha256(json.dumps([self.settings,self.user['role'] if self.user else None,sorted(self.members)],sort_keys=True).encode()).hexdigest()
        return cache.lookup('inbox-unread',self.uid,self.stamp,scope=scope)

    def count(self,lookup,rows=(),items=()):
        ticket,hit=lookup
        if hit is not None:
            count,deadline=hit
            self.next_expiry=min(self.next_expiry,deadline)
            return count
        oldest=self.stamp-RETENTION
        count=sum(not item['read'] and item['created']>oldest for item in items)
        query='SELECT kind,payload,created FROM notifications WHERE user_id=? AND read=0 AND created>?'
        args=(self.uid,oldest)
        if rows:
            # The page is contiguous in this user's ID order, even when some
            # rows were hidden. Neither those nor visible rows need decrypting again.
            bounds=sorted((rows[0]['id'],rows[-1]['id']))
            query+=' AND (id<? OR id>?)'
            args+=tuple(bounds)
        for batch in batched(self.c.execute(query,args),256):
            count+=sum(1 for _ in self.permitted_rows(batch))
        if ticket is not None and not self.c.realtime_dirty:
            self.c.backend.redis_cache.put(ticket,count,self.next_expiry,self.stamp)
        return count


def visible(c,row,uid,members=None,stamp=None):
    view=InboxView(c,uid,stamp if stamp is not None else int(time.time()),members)
    items=view.render_page([row])
    return items[0] if items else None


def unread_count(c,uid,stamp,members=None,*,view=None):
    view=view or InboxView(c,uid,stamp,members)
    return view.count(view.counter_lookup())

def foreground_chat_users(c,uids,stamp,coordinator):
    users=set(uids)
    if coordinator is None or not users:return set()
    candidates={}
    for peer in coordinator.peers_sync('inbox'):
        uid=peer['uid']
        data=peer['metadata']
        token=data.get('session_token')
        if uid in users and peer['room']==('inbox',uid) and token and data.get('chat_active') is True and stamp-CHAT_ACTIVITY_TTL<data.get('seen',0)<=stamp:
            candidates.setdefault(token,set()).add(uid)
    active=set()
    tokens=list(candidates)
    for start in range(0,len(tokens),200):
        batch=tokens[start:start+200]
        placeholders=','.join('?' for _ in batch)
        rows=c.execute("SELECT token,user_id FROM sessions WHERE token IN ("+placeholders+") AND stage='full' AND expires>?",(*batch,stamp))
        active.update(row['user_id'] for row in rows if row['user_id'] in candidates[row['token']])
    return active


def chat_is_foreground(c,uid,stamp,coordinator):
    return uid in foreground_chat_users(c,(uid,),stamp,coordinator)

def create_notifications_router(db,ready,tokens,rate,gate,now,fail,public_url,coordinator=None):
    r=Router();live_counts={};last_purge=[0]
    def inbox(c,uid,after=None,before=None):
        if now()-last_purge[0]>=60:
            c.execute('DELETE FROM notifications WHERE created<=?',(now()-RETENTION,));last_purge[0]=now()
        rooms=c.execute(
            'SELECT m.space_id,s.chat_cleared,r.message_id FROM space_members m '
            'JOIN spaces s ON s.id=m.space_id '
            'LEFT JOIN chat_reads r ON r.space_id=m.space_id AND r.user_id=m.user_id WHERE m.user_id=?',(uid,)
        ).fetchall()
        members={row['space_id'] for row in rooms}
        view=InboxView(c,uid,now(),members)
        # Take a generation ticket before any page data contributes to a cached count.
        lookup=view.counter_lookup()
        rows=c.execute('SELECT * FROM notifications WHERE user_id=? AND (? IS NULL OR id>?) AND (? IS NULL OR id<?) ORDER BY id '+('ASC' if after is not None else 'DESC')+' LIMIT 100',(uid,after,after,before,before)).fetchall()
        items=view.render_page(rows)
        unread=view.count(lookup,rows,items)
        if after is None and before is not None:
            cursor=c.execute('SELECT COALESCE(MAX(id),0) FROM notifications WHERE user_id=?',(uid,)).fetchone()[0]
        else:
            cursor=max((row['id'] for row in rows),default=after or 0)
        cleared={row['space_id']:row['chat_cleared'] for row in rooms if row['chat_cleared']>0}
        reads={row['space_id']:row['message_id'] for row in rooms if row['message_id'] is not None}
        for sid,mid in cleared.items():reads[sid]=max(reads.get(sid,0),mid)
        from app.modules.family_photo_events import read_map
        from app.modules.family_photo_access import has_access
        reads.update({'telegram:'+gid:mid for gid,mid in read_map(view.settings).items() if view.user and has_access(view.settings,view.user['role'],gid)})
        list_invitations={}
        for row in c.execute("SELECT id,kind,payload,read,created FROM notifications WHERE user_id=? "
                             "AND kind='federated_task_invitation' AND created>?",(uid,view.stamp-RETENTION)):
            data=json.loads(row['payload'])
            if view.permitted(row,data):
                notice,_=view.list_notices[tuple(data[key] for key in ('peer_id','sender_id','invitation_id','list_id'))]
                list_invitations[str(row['id'])]={'pending':notice['status']=='pending','read':bool(row['read'])}
        result={'items':items,'unread':unread,'cursor':cursor,'more':len(rows)==100,'chat_cleared':cleared,
                'message_reads':reads,'list_invitations':list_invitations}
        return result,view.next_expiry,members

    def live_snapshot(uid,after=None,*,chat=False):
        with db() as c:
            result,expiry,members=inbox(c,uid,after)
            latest=c.execute(
                'SELECT COALESCE(MAX((SELECT m.id FROM messages m WHERE m.space_id=sm.space_id '
                'ORDER BY m.id DESC LIMIT 1)),0) FROM space_members sm WHERE sm.user_id=?',(uid,)
            ).fetchone()[0] if chat else None
            # Only participant-scoped public state, never SDP/device payloads.
            rows=c.execute(
                "SELECT 0 AS source,id,status,answered,connected FROM calls WHERE (caller_id=? OR recipient_id=?) "
                "AND status IN ('ringing','connecting','active') "
                "UNION ALL SELECT 1,id,status,NULL,NULL FROM federation_calls "
                "WHERE recipient_id=? AND status IN ('ringing','connecting','active') "
                "UNION ALL SELECT 2,id,status,NULL,NULL FROM federation_call_links "
                "WHERE user_id=? AND status IN ('preparing','ringing','connecting','active') ORDER BY source,id",
                (uid,uid,uid,uid)
            ).fetchall()
        calls=[[],[],[]]
        for row in rows:
            calls[row[0]].append(tuple(row)[1:])
        return result,expiry,latest,tuple(tuple(group) for group in calls),members

    @r.put('/api/notifications/preferences')
    def preferences(data:NotificationPreferences,request:Request):
        s=ready(request)
        with db() as c:
            c.execute('BEGIN IMMEDIATE')
            settings=json.loads(c.execute('SELECT settings FROM users WHERE id=?',(s['user_id'],)).fetchone()[0]);settings['notifications']=data.model_dump()
            c.execute('UPDATE users SET settings=? WHERE id=?',(json.dumps(settings),s['user_id']))
        return data.model_dump()
    @r.get('/api/notifications')
    def listing(request:Request,after:int|None=Query(default=None,ge=0),before:int|None=Query(default=None,ge=1)):
        s=ready(request)
        with db() as c:return inbox(c,s['user_id'],after,before)[0]
    @r.post('/api/notifications/read-all')
    def read_all(request:Request):
        s=ready(request)
        with db() as c:c.execute('UPDATE notifications SET read=1 WHERE user_id=?',(s['user_id'],))
        return {'ok':True}
    @r.patch('/api/notifications/{nid}')
    def read(nid:int,request:Request):
        s=ready(request)
        with db() as c:
            changed=c.execute('UPDATE notifications SET read=1 WHERE id=? AND user_id=?',(nid,s['user_id'])).rowcount
            if not changed:fail(404,localized_message('notificationNotFound'))
        return {'ok':True}
    @r.delete('/api/notifications/{nid}')
    def remove(nid:int,request:Request):
        s=ready(request)
        with db() as c:c.execute('DELETE FROM notifications WHERE id=? AND user_id=?',(nid,s['user_id']))
        return {'ok':True}
    @r.post('/api/presence')
    def heartbeat(request:Request):
        s=ready(request);rate(request,'heartbeat',120,period=60,subject=s['user_id'])
        with db() as c:
            c.execute('BEGIN IMMEDIATE')
            # A racing heartbeat must not resurrect activity after logout/revocation.
            if not c.execute("SELECT 1 FROM sessions WHERE token=? AND expires>? AND stage='full'",(s['token'],now())).fetchone():fail(401,localized_message('sessionTerminated'))
            c.execute('INSERT INTO session_presence VALUES(?,?) ON CONFLICT(session_token) DO UPDATE SET last_seen=excluded.last_seen',(s['token'],now()))
            c.execute('INSERT INTO user_presence VALUES(?,?) ON CONFLICT(user_id) DO UPDATE SET last_seen=excluded.last_seen',(s['user_id'],now()))
        return {'ok':True}
    @r.get('/api/presence')
    def contacts(request:Request,scope:str=Query(default='contacts')):
        s=ready(request)
        if scope not in ('contacts','admin'):fail(422,localized_message('unknownUserList'))
        if scope=='admin' and s['role'] not in ('owner','admin'):fail(403,localized_message('availableToAdministrator'))
        with db() as c:
            ids={row[0] for row in c.execute('SELECT id FROM users')} if scope=='admin' else {row[0] for row in c.execute('SELECT DISTINCT b.user_id FROM space_members a JOIN space_members b ON b.space_id=a.space_id WHERE a.user_id=?',(s['user_id'],))}
            from app.people_names import names
            return {'users':actors(c,ids,now(),include_history=scope=='admin'),'people_names':names(json.loads(s['settings'])),'account_deletion':s.get('account_deletion')}
    @r.websocket('/api/live/inbox')
    async def live(ws:WebSocket):
        accepted=False;counted=None;lease=None;chat_active=False
        dirty=asyncio.Event();receiver=waker=None
        loop=asyncio.get_running_loop();pending_wake=None
        chat_members=None;room_keys=set()
        def update_room_keys(members):
            nonlocal chat_members,room_keys
            if coordinator and members!=chat_members:
                from app.multiprocess import room_signal
                chat_members=members
                room_keys={room_signal(coordinator.channel,'chat',room) for room in members}
        def match_chat_rooms(signals):
            return chat_members is None or not room_keys.isdisjoint(signals)
        def wake():
            nonlocal pending_wake
            pending_wake=None;dirty.set()
        async def invalidate():
            nonlocal pending_wake
            if not coordinator.listening or not INBOX_WAKE_DELAY:
                if pending_wake:pending_wake.cancel()
                wake()
            elif pending_wake is None and not dirty.is_set():
                # PostgreSQL's global signal can fire several times for one
                # active room. Short batching keeps the independent watchdog.
                pending_wake=loop.call_later(INBOX_WAKE_DELAY,wake)
        async def activity(data,s):
            nonlocal chat_active
            if 'chat_active' not in data:return
            if type(data['chat_active']) is not bool:fail(422,localized_message('invalidMessageSectionStatus'))
            chat_active=data['chat_active']
            if lease:await lease.update({'session_token':s['token'],'chat_active':chat_active,'seen':now()})
        def auth():
            req=SimpleNamespace(cookies=ws.cookies,headers=ws.headers,method='GET',client=ws.client)
            return ready(req),req
        try:
            if ws.headers.get('origin','').rstrip('/')!=public_url:await ws.close(code=4403);return
            async with gate.shared():
                s,req=await blocking(auth)
                await blocking(rate,req,'inbox-connect',120,subject=s['user_id'])
            if coordinator:
                from app.multiprocess import PeerLimit
                try:lease=await coordinator.register_peer('inbox',s['user_id'],('inbox',s['user_id']),secrets.token_urlsafe(18))
                except PeerLimit:await ws.close(code=4429);return
            else:
                if live_counts.get(s['user_id'],0)>=12:await ws.close(code=4429);return
                counted=s['user_id'];live_counts[counted]=live_counts.get(counted,0)+1
            await ws.accept();accepted=True
            hello=json.loads(await asyncio.wait_for(ws.receive_text(),10))
            if not isinstance(hello,dict) or hello.get('type')!='auth':fail(403,localized_message('connectionConfirmationRequired'))
            tokens.check_csrf(SimpleNamespace(headers={'x-csrf-token':str(hello.get('csrf',''))}),s['csrf'])
            if coordinator:coordinator.subscribe_changes(invalidate,note_changes=False,match_chat_rooms=match_chat_rooms)
            async with gate.shared_wait():
                s,req=await blocking(auth)
                await activity(hello,s)
                dirty.clear()
                initial,next_refresh,chat_cursor,calls_cursor,members=await blocking(live_snapshot,s['user_id'],chat=True)
                update_room_keys(members)
            cursor=initial['cursor'];unread=initial['unread'];cleared=initial['chat_cleared'];reads=initial['message_reads']
            list_invitations=initial['list_invitations']
            await ws.send_json({'type':'ready','call_events':True,**initial})
            receiver=asyncio.create_task(ws.receive_text())
            waker=asyncio.create_task(dirty.wait())
            while True:
                done,_=await asyncio.wait((receiver,waker),timeout=1,return_when=asyncio.FIRST_COMPLETED)
                data=None
                if receiver in done:
                    raw=receiver.result()
                    if len(raw)>2000:fail(413,localized_message('tooLargeRequest'))
                    data=json.loads(raw)
                    if not isinstance(data,dict) or data.get('type') not in ('ping','activity'):fail(422,localized_message('unknownAction'))
                    receiver=asyncio.create_task(ws.receive_text())
                changed=dirty.is_set()
                if changed:
                    waker.cancel()
                    await asyncio.gather(waker,return_exceptions=True)
                    dirty.clear()
                    waker=asyncio.create_task(dirty.wait())
                # Keep the independent 1-second security watchdog. An idle data
                # subscription must never delay session revocation or expiry.
                async with gate.shared_wait():
                    current,_=await blocking(auth)
                    if data is not None:
                        if data.get('type')=='activity' and 'chat_active' not in data:fail(422,localized_message('messageSectionStatusRequired'))
                        await activity(data,current)
                    interval=coordinator.recovery_interval if coordinator else 1
                    refresh=changed or now()>=next_refresh or interval==1
                    if refresh:
                        updates,next_refresh,latest,latest_calls,members=await blocking(live_snapshot,current['user_id'],cursor,chat=chat_active)
                        update_room_keys(members)
                        next_refresh=min(next_refresh,now()+interval)
                        if not chat_active:latest=chat_cursor
                if data and data.get('type')=='activity':await ws.send_json({'type':'activity','chat_active':chat_active})
                if data and data.get('type')=='ping':await ws.send_json({'type':'pong'})
                if not refresh:continue
                if latest_calls!=calls_cursor:
                    await ws.send_json({'type':'calls_changed'})
                    calls_cursor=latest_calls
                if latest!=chat_cursor:
                    await ws.send_json({'type':'chat_changed'})
                    chat_cursor=latest
                cursor=updates['cursor']
                if (updates['items'] or updates['unread']!=unread or updates['chat_cleared']!=cleared
                        or updates['message_reads']!=reads or updates['list_invitations']!=list_invitations):
                    await ws.send_json({'type':'notifications',**updates})
                unread=updates['unread'];cleared=updates['chat_cleared'];reads=updates['message_reads']
                list_invitations=updates['list_invitations']
                if updates['more']:dirty.set()
        except (HTTPError,ValueError,TypeError,asyncio.TimeoutError):
            with suppress(RuntimeError,WebSocketDisconnect):await ws.close(code=4401 if accepted else 4403)
        except WebSocketDisconnect:pass
        finally:
            if coordinator:coordinator.unsubscribe_changes(invalidate)
            if pending_wake:pending_wake.cancel()
            tasks=[t for t in (receiver,waker) if t is not None]
            for task in tasks:task.cancel()
            await asyncio.gather(*tasks,return_exceptions=True)
            if lease:await lease.close()
            if counted:
                live_counts[counted]-=1
                if not live_counts[counted]:live_counts.pop(counted,None)
    live.origin=public_url
    live.authorize=ready
    return r
