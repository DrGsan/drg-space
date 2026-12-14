"""One admin account report. These logical row sizes are distinct from quota charges."""
from dataclasses import dataclass

from app import quota


# The owner of a row may be reached through a parent. Never bill the join
# column itself. For comments keep both the author and the note owner.
DIRECT = (
    'authenticators', 'expense_events', 'note_favorites', 'password_resets', 'users',
    'notes', 'tasks', 'files', 'notifications', 'user_limits', 'media', 'recovery_codes',
    'sessions', 'spaces', 'space_members', 'messages', 'note_permissions', 'task_lists',
)
PARENTS = {
    **{table: (*quota.PARENTS[table], 'user_id') for table in (
        'task_details', 'expense_entries', 'note_revisions',
        'note_databases', 'database_records', 'collaborative_docs',
    )},
    'task_list_members': ('task_lists', 'list_id', 'id', 'owner_id'),
    'expense_shares': ('expense_events', 'event_id', 'id', 'user_id'),
    'note_comments': ('notes', 'note_id', 'id', 'user_id'),
    'shares': ('notes', 'note_id', 'id', 'user_id'),
    'refresh_tokens': ('sessions', 'session_token', 'token', 'user_id'),
}
NOTE_TABLES = {'notes','note_revisions','note_databases','database_records','collaborative_docs','note_comments'}

# libpq buffers a result set. Page large payloads by primary key, without
# OFFSET or a separate query for every account. SQLite already streams rows.
PAGE_KEYS = {
    'notes':'id', 'note_revisions':'id', 'note_comments':'id', 'note_databases':'note_id',
    'database_records':'note_id', 'collaborative_docs':'note_id', 'notifications':'id',
    'messages':'id', 'files':'id', 'tasks':'id', 'task_details':'task_id',
    'expense_entries':'id', 'expense_events':'id',
}
PAGE_SIZE = 256


@dataclass
class Usage:
    data_bytes: int = 0
    note_content_bytes: int = 0
    media_bytes: int = 0
    file_bytes: int = 0
    file_count: int = 0
    images: int = 0
    tasks: int = 0
    notes: int = 0
    sessions: int = 0
    friend: bool = False
    limits: dict | None = None


def _rows(c, table):
    if table in PARENTS:
        parent, fk, pk, owner = PARENTS[table]
        query = f'SELECT x.*,p.{owner} AS _owner FROM {table} x JOIN {parent} p ON p.{pk}=x.{fk}'
    else:
        query = f'SELECT x.* FROM {table} x'
    key = PAGE_KEYS.get(table)
    if not key or c.backend.kind == 'sqlite':
        yield from c.execute(query)
        return
    last = None
    while True:
        where = '' if last is None else f' WHERE x.{key}>?'
        args = () if last is None else (last,)
        count = 0
        for row in c.execute(query + where + f' ORDER BY x.{key} LIMIT {PAGE_SIZE}',args):
            last = row[key]
            count += 1
            yield row
        if count < PAGE_SIZE:
            return


def _sizes(row, content_fields=()):
    total = content = 0
    for name,value in zip(row.keys(),row):
        if name == '_owner' or value is None:
            continue
        if isinstance(value,str):
            size = len(value.encode('utf-8'))
        elif isinstance(value,bytes):
            size = len(value)
        else:
            total += 8
            continue
        total += size
        if name in content_fields:
            content += size
    return total,content


def account_usage(c, users, viewer, stamp):
    """Scan each source once, using the normal decryption and quota boundaries."""
    report = {user['id']:Usage() for user in users}
    by_login = {user['login']:user['id'] for user in users}
    for table in (*DIRECT,*PARENTS):
        owner = '_owner' if table in PARENTS else quota.DIRECT.get(table,'user_id')
        fields = quota.FIELDS[table] if table in NOTE_TABLES else ()
        for row in _rows(c,table):
            size,content = _sizes(row,fields)
            if content and row[owner] in report:
                report[row[owner]].note_content_bytes += content
            account = report.get(row['user_id'] if table=='note_comments' else row[owner])
            if account is None:
                continue  # An account created after the account list was read.
            account.data_bytes += size
            if table == 'files':
                account.file_bytes += row['size']
                account.file_count += int(row['kind']=='file')
            elif table == 'media':
                account.media_bytes += row['size']
                account.images += 1
            elif table == 'notes':
                account.notes += 1
            elif table == 'tasks':
                account.tasks += 1
            elif table == 'sessions':
                account.sessions += int(row['stage']=='full' and row['expires']>stamp)
            elif table == 'user_limits':
                account.limits = {'limit_bytes':row['limit_bytes'],'used_bytes':row['used_bytes']}

    for row in c.execute('SELECT x.*,n.user_id AS _owner FROM share_sessions x '
                         'JOIN shares s ON s.token=x.share_token JOIN notes n ON n.id=s.note_id'):
        if row['_owner'] in report:
            report[row['_owner']].data_bytes += _sizes(row)[0]
    for table,left,right in [('social_requests','sender_id','recipient_id'),('friendships','first_id','second_id')]:
        for row in _rows(c,table):
            size = _sizes(row)[0]
            pair = {row[left],row[right]}
            for uid in pair:
                if uid in report:
                    report[uid].data_bytes += size
                    if table=='friendships' and viewer in pair and uid!=viewer:
                        report[uid].friend = True
    for row in _rows(c,'invites'):
        # Logins are encrypted in different column contexts. Match their decoded values.
        uid = by_login.get(row['login'])
        if uid is not None:
            report[uid].data_bytes += _sizes(row)[0]
    for uid,account in report.items():
        if account.limits is None:
            account.limits = quota.summary(c,uid)
    return report
