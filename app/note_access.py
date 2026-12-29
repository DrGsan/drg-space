"""Page-scoped guest access, stored in the existing encrypted settings store.

Workspace membership is the default in workspaces. Personal pages require an
explicit grant to a confirmed friend, scoped to a branch under the same owner.
"""
from app.i18n import message as localized_message
import json
import re
import copy
from app import workspace_management as management

PREFIX='note-access:'
ROLES={'viewer','commenter','editor','none'}

def validate(value):
    if not isinstance(value,dict) or set(value)!={'version','members'} or type(value['version']) is not int or value['version']!=1 or not isinstance(value['members'],dict) or len(value['members'])>500:
        raise ValueError(localized_message('invalidPageAccessSettings'))
    if any(not isinstance(uid,str) or not re.fullmatch(r'[a-f0-9]{32}',uid) or not isinstance(role,str) or role not in ROLES for uid,role in value['members'].items()):
        raise ValueError(localized_message('invalidPageParticipants'))
    return value

class AccessIndex:
    def __init__(self,c):
        self.pages={n['id']:dict(n) for n in c.execute('SELECT id,user_id,space_id,parent_id,deleted FROM notes')}
        spaces=list(c.execute('SELECT id,owner_id,kind FROM spaces'))
        self.spaces={s['id']:s['owner_id'] for s in spaces};self.kinds={s['id']:s['kind'] for s in spaces}
        self.members={}
        for m in c.execute('SELECT space_id,user_id FROM space_members'):self.members.setdefault(m['space_id'],set()).add(m['user_id'])
        from app.account_lifecycle import PREFIX as ACCOUNT_DELETION
        self.rules={};self.deleting_users=set()
        for row in c.execute('SELECT key,value FROM app_settings WHERE key LIKE ? OR key LIKE ?',(PREFIX+'%',ACCOUNT_DELETION+'%')):
            if row['key'].startswith(ACCOUNT_DELETION):
                self.deleting_users.add(row['key'][len(ACCOUNT_DELETION):])
            else:self.rules[row['key'][len(PREFIX):]]=validate(json.loads(row['value']))['members']
        self.permissions={(p['note_id'],p['user_id']):p['role'] for p in c.execute('SELECT * FROM note_permissions')}
        self.users={r[0] for r in c.execute('SELECT id FROM users')}
        self.management=management.configs(c)
        from app.space_profiles import templates
        self.templates=templates(c)
        self.audiences=management.audiences(c)
        from app.workspace_lifecycle import deletions
        self.deletions=deletions(c)
        self.friendships={(r['first_id'],r['second_id']):r['space_id'] for r in c.execute('SELECT first_id,second_id,space_id FROM friendships')}
        self.personal_owners={self.pages[nid]['user_id'] for nid in self.rules if nid in self.pages and not self.pages[nid]['space_id']}
        self.personal_guests={}
        # A linked Notion copy cannot acquire a guest via a shared parent.
        self.linked_pages={r[0] for r in c.execute("SELECT p.note_id FROM notion_pages p JOIN notion_roots r ON r.id=p.root_id WHERE r.status!='detached'")} if self.personal_owners else set()
        self.scopes={}
    def chain(self,n):
        seen=set()
        while n and n['id'] not in seen:
            seen.add(n['id']);yield n
            parent=self.pages.get(n['parent_id']) if n['parent_id'] else None
            if not parent or parent['space_id']!=n['space_id'] or (not n['space_id'] and parent['user_id']!=n['user_id']):break
            n=parent
    def friends(self,owner,uid):
        sid=self.friendships.get(tuple(sorted((owner,uid))))
        return (sid is not None and sid not in self.deletions and self.kinds.get(sid)=='friends'
                and owner not in self.deleting_users and uid not in self.deleting_users)
    def guest_roles(self,n):
        """Resolve each private branch once per index, copying only at ACL boundaries."""
        if n['space_id'] or n['user_id'] not in self.personal_owners:return {}
        pending=[];roles={}
        for page in self.chain(self.pages.get(n['id'])):
            if page['id'] in self.personal_guests:
                roles=self.personal_guests[page['id']];break
            pending.append(page)
        for page in reversed(pending):
            nid=page['id']
            if page['deleted'] is not None or nid in self.linked_pages:roles={}
            elif nid in self.rules:
                roles=roles.copy()
                for uid,role in self.rules[nid].items():
                    if role!='none' and uid in self.users and self.friends(page['user_id'],uid):roles[uid]=role
                    else:roles.pop(uid,None)
            self.personal_guests[nid]=roles
        return roles
    def personal_role(self,n,uid):
        return self.guest_roles(n).get(uid)
    def personal_shared(self,n):
        return bool(self.guest_roles(n))
    def visible(self,n,uid):
        if n['space_id'] in self.deletions:return False
        if not n['space_id']:return n['user_id']==uid or self.personal_role(n,uid) is not None
        if self.workspace_manager(n['space_id'],uid):return True
        scope,policy=self.scope(n)
        if policy and policy['mode']=='restricted':return bool(self.sources(n,uid))
        for ancestor in scope:
            rule=self.rules.get(ancestor['id'],{}).get(uid)
            if rule:return rule!='none'
        return uid in self.members.get(n['space_id'],set())
    def personal(self,n,uid):
        return not n['space_id'] or self.kinds.get(n['space_id'])=='friends' or uid not in self.members.get(n['space_id'],set())
    def role(self,n,uid):
        if (n['user_id']==uid and not self.work_space(n['space_id'])) or self.spaces.get(n['space_id'])==uid or self.workspace_manager(n['space_id'],uid):return 'editor'
        if not n['space_id']:return self.personal_role(n,uid) or 'viewer'
        scope,policy=self.scope(n)
        if policy and policy['mode']=='restricted':
            sources=self.sources(n,uid)
            return max((s['role'] for s in sources),key=lambda r:management.ROLES[r],default='viewer')
        for ancestor in scope:
            role=self.rules.get(ancestor['id'],{}).get(uid) or self.permissions.get((ancestor['id'],uid))
            if role:return role if role!='none' else 'viewer'
        return 'editor'
    def work_space(self,sid):
        return self.kinds.get(sid)=='family' and self.templates.get(sid,'family') in {'project','organization'}
    def workspace_manager(self,sid,uid):
        return (self.kinds.get(sid)=='family' and uid in self.members.get(sid,set())
                and (self.spaces.get(sid)==uid or uid in self.management.get(sid,management.default())['admins']))
    def scope(self,n):
        if n['id'] not in self.scopes:
            chain=[];policy=None
            for ancestor in self.chain(n):
                chain.append(ancestor)
                candidate=self.audiences.get(ancestor['id'])
                if candidate and candidate['mode']!='inherit':policy=candidate;break
            self.scopes[n['id']]=(chain,policy)
        return self.scopes[n['id']]
    def sources(self,n,uid):
        if not n['space_id']:
            if n['user_id']==uid:return [{'kind':'personal','label':'Личная страница','role':'editor'}]
            role=self.personal_role(n,uid)
            if not role:return []
            inherited=uid not in self.rules.get(n['id'],{})
            return [{'kind':'person','label':'Доступ от родительской страницы' if inherited else 'Личное приглашение','role':role,'inherited':inherited}]
        sid=n['space_id'];member=uid in self.members.get(sid,set())
        if self.workspace_manager(sid,uid):return [{'kind':'manager','label':'Владелец пространства' if self.spaces.get(sid)==uid else 'Администратор пространства','role':'editor'}]
        scope,policy=self.scope(n)
        if not policy or policy['mode']!='restricted':
            if not self.visible(n,uid):return []
            inherited=not member and uid not in self.rules.get(n['id'],{})
            label='Участник пространства' if member else 'Доступ от родительской страницы' if inherited else 'Личное приглашение'
            return [{'kind':'workspace' if member else 'person','label':label,'role':self.role(n,uid),'inherited':inherited}]
        if n['user_id']==uid and member and not self.work_space(sid):return [{'kind':'creator','label':'Создатель страницы','role':'editor'}]
        sources=[];config=self.management.get(sid,management.default())
        if member:
            for tid,role in policy['teams'].items():
                team=config['teams'].get(tid)
                if team and uid in team['members']:sources.append({'kind':'team','id':tid,'label':team['name'],'role':role,'inherited':len(scope)>1})
        direct=None;override=None
        for ancestor in scope:
            if direct is None:direct=self.rules.get(ancestor['id'],{}).get(uid)
            if override is None:override=self.permissions.get((ancestor['id'],uid))
        if direct!='none':
            personal=direct or (policy['members'].get(uid) if member else None)
            if personal:
                inherited=uid not in self.rules.get(n['id'],{}) and (direct is not None or len(scope)>1)
                sources.append({'kind':'person','label':'Доступ от родительской страницы' if inherited else 'Личное разрешение','role':override or personal,'inherited':inherited})
        return sources
    def participants(self,n):
        if not n['space_id']:return {n['user_id'],*self.guest_roles(n)}
        users=set(self.members.get(n['space_id'],set()))
        scope,policy=self.scope(n)
        for ancestor in scope:users.update(self.rules.get(ancestor['id'],{}))
        return {uid for uid in users if uid in self.users and self.visible(n,uid)}

def access_index(c):
    if not hasattr(c,'__dict__'):return AccessIndex(c)
    if getattr(c,'note_access_index',None) is None:c.note_access_index=AccessIndex(c)
    return c.note_access_index

def _personal_index(c,n):
    # Keep ordinary private reads independent of the full workspace catalog.
    index=getattr(c,'note_access_index',None)
    if index is not None:return index
    rule=c.execute('''WITH RECURSIVE branch(id,parent_id,user_id) AS (
        SELECT id,parent_id,user_id FROM notes WHERE id=? AND space_id IS NULL
        UNION SELECT p.id,p.parent_id,p.user_id FROM notes p JOIN branch b
        ON p.id=b.parent_id AND p.user_id=b.user_id WHERE p.space_id IS NULL
    ) SELECT 1 FROM branch b JOIN app_settings s ON s.key=? || b.id LIMIT 1''',(n['id'],PREFIX)).fetchone()
    return access_index(c) if rule else None

def personal_shared(c,n):
    if n['space_id']:return False
    index=_personal_index(c,n)
    return index is not None and index.personal_shared(n)

def can_view(c,n,uid):
    if not n['space_id']:
        if n['user_id']==uid:return True
        index=_personal_index(c,n)
        return index is not None and index.visible(n,uid)
    return access_index(c).visible(n,uid)
def participants(c,n):return access_index(c).participants(n)
def visible_ids(c,uid):
    index=access_index(c)
    return {nid for nid,n in index.pages.items() if index.visible(n,uid)}

def save_rule(c,nid,uid,role):
    row=c.execute('SELECT value FROM app_settings WHERE key=?',(PREFIX+nid,)).fetchone()
    value=validate(json.loads(row['value'])) if row else {'version':1,'members':{}}
    if role is None:value['members'].pop(uid,None)
    else:value['members'][uid]=role
    validate(value)
    if value['members']:c.execute('INSERT INTO app_settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',(PREFIX+nid,json.dumps(value,separators=(',',':'))))
    else:c.execute('DELETE FROM app_settings WHERE key=?',(PREFIX+nid,))
    management.invalidate(c,dirty=True)

def remove_page_settings(c,ids):
    for nid in ids:
        from app.notion_sync.pending_assets import published
        published(c,nid)
        from app.note_trash import forget
        forget(c,[nid])
        from app.note_lifecycle import PREFIX as DELETION_PREFIX
        c.execute('DELETE FROM app_settings WHERE key=?',(DELETION_PREFIX+nid,))
        c.execute('DELETE FROM app_settings WHERE key=?',(PREFIX+nid,))
        c.execute('DELETE FROM app_settings WHERE key=?',(management.AUDIENCE_PREFIX+nid,))
    management.invalidate(c)

def purge_orphans(c):
    pages={r['id']:r for r in c.execute('SELECT id,space_id,user_id FROM notes')};users={r[0] for r in c.execute('SELECT id FROM users')}
    friendships={(r[0],r[1]) for r in c.execute('SELECT first_id,second_id FROM friendships')}
    for row in c.execute('SELECT key,value FROM app_settings WHERE key LIKE ?',(PREFIX+'%',)).fetchall():
        if row['key'][len(PREFIX):] not in pages:c.execute('DELETE FROM app_settings WHERE key=?',(row['key'],));continue
        page=pages[row['key'][len(PREFIX):]]
        value=validate(json.loads(row['value']));kept={uid:role for uid,role in value['members'].items() if uid in users and
            (page['space_id'] or tuple(sorted((page['user_id'],uid))) in friendships)}
        if kept!=value['members']:
            value['members']=kept
            if kept:c.execute('UPDATE app_settings SET value=? WHERE key=?',(json.dumps(value),row['key']))
            else:c.execute('DELETE FROM app_settings WHERE key=?',(row['key'],))
    management.purge(c)

def validate_archive(c,fail):
    try:
        index=AccessIndex(c);users={r[0] for r in c.execute('SELECT id FROM users')}
        for nid,rules in index.rules.items():
            n=index.pages.get(nid)
            if not n:raise ValueError('Missing shared page')
            for uid,role in rules.items():
                if not n['space_id'] and (nid in index.linked_pages or uid==n['user_id'] or tuple(sorted((n['user_id'],uid))) not in index.friendships):
                    raise ValueError('Invalid personal note guest')
                if uid not in users or (role=='none' and (uid==index.spaces.get(n['space_id']) or uid==n['user_id'] and not index.work_space(n['space_id']))):raise ValueError('Invalid participant')
    except (ValueError,TypeError):fail()

def revoke_workspace_grants(c,sid,uid):
    index=access_index(c)
    for nid,page in list(index.pages.items()):
        if page['space_id']==sid and index.rules.get(nid,{}).get(uid) in ('viewer','commenter','editor'):save_rule(c,nid,uid,None)

def copy_access(c,source,target):
    """Pin the effective explicit boundary when moving/copying a branch."""
    if not source['space_id']:
        # A move keeps its own rules. A new copy inherits its destination's
        # audience but must not lift a restriction or invite anyone by itself.
        if source['id']==target or not c.execute('SELECT 1 FROM app_settings WHERE key=?',(PREFIX+source['id'],)).fetchone():return
        index=access_index(c)
        parents=list(index.chain(index.pages[target]))[1:]
        for uid,role in index.rules.get(source['id'],{}).items():
            inherited=next((index.rules[p['id']][uid] for p in parents if uid in index.rules.get(p['id'],{})),None)
            if role=='none' or management.ROLES[role]<management.ROLES.get(inherited,0):
                save_rule(c,target,uid,role)
        return
    index=access_index(c);scope,policy=index.scope(source)
    if not policy:return
    value=copy.deepcopy(policy);value['revision']=management.get_audience(c,target)['revision']+1
    direct={};permissions={}
    for ancestor in scope:
        for uid,role in index.rules.get(ancestor['id'],{}).items():direct.setdefault(uid,role)
        for (nid,uid),role in index.permissions.items():
            if nid==ancestor['id']:permissions.setdefault(uid,role)
    target_page=index.pages[target]
    for uid,role in direct.items():
        if role=='none' and uid in (target_page['user_id'],index.spaces.get(source['space_id'])):continue
        save_rule(c,target,uid,role)
    for uid,role in permissions.items():
        c.execute('INSERT INTO note_permissions VALUES(?,?,?) ON CONFLICT(note_id,user_id) DO UPDATE SET role=excluded.role',(target,uid,role))
    management.save_audience(c,target,value)

def pin_before_move(c,n,new_parent):
    if n['parent_id']!=new_parent:copy_access(c,n,n['id'])

def profile(c,uid,stamp):
    from app.notifications import actor
    if not hasattr(c,'note_profiles'):c.note_profiles={}
    if uid not in c.note_profiles:c.note_profiles[uid]=actor(c,uid,stamp)
    return c.note_profiles[uid]

def visible_rows(c,uid,columns='*',include_deleted=False):
    identities=sorted(visible_ids(c,uid));rows=[]
    for start in range(0,len(identities),400):
        batch=identities[start:start+400]
        rows.extend(c.execute('SELECT '+columns+' FROM notes WHERE id IN ('+','.join('?' for _ in batch)+')'+('' if include_deleted else ' AND deleted IS NULL'),tuple(batch)).fetchall())
    return rows

def connected_by_page(c,a,b):
    index=access_index(c)
    return any(not n['deleted'] and index.visible(n,a) and index.visible(n,b) for n in index.pages.values())
