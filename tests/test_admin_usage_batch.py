"""Account storage must retain the same attribution when users are read together."""
import pytest

from tests.test_next_features import ok
from tests.test_security import m, owner, reset


AUTHOR, READER, OTHER = ('a' * 32, 'b' * 32, 'c' * 32)
SPACE = 's' * 16


@pytest.fixture
def accounts():
    client, _, _ = owner()
    stamp = m.now()
    with m.db() as db:
        for uid, login in [(AUTHOR, 'author'), (READER, 'reader'), (OTHER, 'other')]:
            db.execute('INSERT INTO users(id,login,password,role,created) VALUES(?,?,?,?,?)',
                       (uid, login, 'test', 'member', stamp))
        db.execute('INSERT INTO spaces(id,kind,name,owner_id,created) VALUES(?,?,?,?,?)',
                   (SPACE, 'friends', 'Friends', AUTHOR, stamp))
        for uid in (AUTHOR, READER):
            db.execute('INSERT INTO space_members VALUES(?,?,?)', (SPACE, uid, stamp))
    return client


def usage(client):
    report = ok(client.get('/api/admin/users'))
    users = {u['id']: u for u in report['users']}
    assert len(users) == len(report['users']) == 4
    for field in ('file_bytes', 'media_bytes', 'note_content_bytes'):
        assert report[field] == sum(u[field] for u in users.values())
    for u in users.values():
        assert u['total_bytes'] == u['data_bytes'] + u['file_bytes'] + u['media_bytes']
    return users


def test_note_content_and_comment_row_have_different_owners(accounts):
    note, record, comment = 'n' * 16, 'r' * 16, 'c' * 16
    stamp = m.now()
    title, body, icon = 'Идеи', 'Готово ✨', '📒'
    state = b'\x00\xff\x01\x80'
    props, views, fields = '["Дата"]', '["Таблица"]', '{"day":"вчера"}'
    with m.db() as db:
        for nid, uid, label in [(note, AUTHOR, title), (record, READER, 'Строка')]:
            db.execute('INSERT INTO notes(id,user_id,space_id,title,body,icon,created,updated) VALUES(?,?,?,?,?,?,?,?)',
                       (nid, uid, SPACE, label, body, icon, stamp, stamp))
        db.execute('INSERT INTO note_revisions VALUES(?,?,?,?,?,?)', ('v' * 16, note, 'Ранее', 'Текст', None, stamp))
        db.execute('INSERT INTO collaborative_docs VALUES(?,?,?,?)', (note, state, 'epoch', stamp))
        db.execute('INSERT INTO note_databases VALUES(?,?,?,?)', (note, props, views, 1))
        db.execute('INSERT INTO database_records VALUES(?,?,?,?)', (record, note, fields, 1))

    before = usage(accounts)
    assert before[AUTHOR]['note_content_bytes'] == len((title + body + icon + 'РанееТекст' + props + views).encode()) + len(state)
    assert before[READER]['note_content_bytes'] == len(('Строка' + body + icon + fields).encode())
    assert before[OTHER]['note_content_bytes'] == before[OTHER]['passkeys'] == 0

    text, mentions = 'Проверено 👍', '["' + AUTHOR + '"]'
    with m.db() as db:
        db.execute('INSERT INTO note_comments VALUES(?,?,?,?,?,?,?,?,?)',
                   (comment, note, READER, None, None, text, mentions, stamp, 0))
    after = usage(accounts)
    content = len((text + mentions).encode())
    assert after[AUTHOR]['note_content_bytes'] - before[AUTHOR]['note_content_bytes'] == content
    assert after[READER]['note_content_bytes'] == before[READER]['note_content_bytes']
    # The comment row belongs to its writer. Both integer columns occupy eight logical bytes.
    assert after[READER]['data_bytes'] - before[READER]['data_bytes'] == len(comment + note + READER) + content + 16
    for uid in (AUTHOR, OTHER):
        assert after[uid]['data_bytes'] == before[uid]['data_bytes']


def test_relationships_are_counted_once_per_party_and_invites_by_login(accounts):
    before = usage(accounts)
    stamp = m.now()
    request, token = 'q' * 16, 't' * 64
    with m.db() as db:
        db.execute('INSERT INTO friendships VALUES(?,?,?)', (AUTHOR, READER, SPACE))
        db.execute('INSERT INTO social_requests VALUES(?,?,?,?,?,?,?)',
                   (request, 'friends', OTHER, AUTHOR, None, stamp, stamp + 3600))
        db.execute('INSERT INTO invites VALUES(?,?,?,?)', (token, 'reader', stamp + 3600, 0))
        db.execute('INSERT INTO invites VALUES(?,?,?,?)', ('u' * 64, None, stamp + 3600, 0))
    after = usage(accounts)
    friendship = len(AUTHOR + READER + SPACE)
    pending = len(request + 'friends' + OTHER + AUTHOR) + 16
    invite = len(token + 'reader') + 16
    for uid, expected in [(AUTHOR, friendship + pending), (READER, friendship + invite), (OTHER, pending)]:
        assert after[uid]['data_bytes'] - before[uid]['data_bytes'] == expected


def test_files_and_media_do_not_multiply_each_other(accounts):
    stamp = m.now()
    with m.db() as db:
        for i, size in enumerate((13, 17, 29)):
            db.execute('INSERT INTO files(id,user_id,kind,name,size,created,updated) VALUES(?,?,?,?,?,?,?)',
                       (str(i) * 16, AUTHOR, 'file', f'План {i}.txt', size, stamp, stamp))
        db.execute('INSERT INTO files(id,user_id,kind,name,created,updated) VALUES(?,?,?,?,?,?)',
                   ('f' * 16, AUTHOR, 'folder', 'Папка', stamp, stamp))
        for i, (uid, size) in enumerate([(AUTHOR, 31), (AUTHOR, 37), (READER, 41)]):
            db.execute('INSERT INTO media VALUES(?,?,?,?,?,?,?,?)',
                       (str(i) * 32, uid, 'image/png', size, 1, 1, 1, stamp))
    users = usage(accounts)
    for uid, expected in [(AUTHOR, (3, 59, 2, 68)), (READER, (0, 0, 1, 41)), (OTHER, (0, 0, 0, 0))]:
        row = users[uid]
        assert (row['file_count'], row['file_bytes'], row['images'], row['media_bytes']) == expected


def test_report_query_count_is_bounded_across_accounts_and_pages(accounts, monkeypatch):
    from app.account_usage import PAGE_SIZE
    from app.database import Connection

    before = usage(accounts)[AUTHOR]
    stamp = m.now()
    with m.db() as db:
        for i in range(20):
            db.execute('INSERT INTO users(id,login,password,role,created) VALUES(?,?,?,?,?)',
                       (f'{i:032x}',f'person{i}','test','member',stamp))
        for i in range(PAGE_SIZE + 1):
            db.execute('INSERT INTO notifications(user_id,kind,payload,created) VALUES(?,?,?,?)',
                       (AUTHOR,'message','{}',stamp))

    statements = []
    original = Connection._execute
    def counted(self,query,parameters=()):
        statements.append(query)
        return original(self,query,parameters)

    monkeypatch.setattr(Connection,'_execute',counted)
    report = ok(accounts.get('/api/admin/users'))
    assert len(report['users']) == 24
    assert len(statements) < 70
    current = next(u for u in report['users'] if u['id']==AUTHOR)
    alert_bytes = len(AUTHOR + 'message' + '{}') + 3*8  # id, read, created
    assert current['data_bytes'] - before['data_bytes'] == (PAGE_SIZE+1)*alert_bytes
