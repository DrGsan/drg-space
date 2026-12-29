"""Choosing a database layout must never replace a document or its identity."""
import json

from tests.test_security import owner, client, reset, share
from tests.test_admin import backup, headers
from tests.test_note_members import trusted_member, invite
from tests.test_social import family
from app import main as m
from app.modules.notion import DEFAULT_PROPERTIES, DEFAULT_VIEWS


def page(c, **payload):
    response = c.post('/api/notes', json={'title': 'Личные планы', **payload})
    assert response.status_code == 200, response.text
    return response.json()


def convert(c, nid, version=1, initial_view='list'):
    return c.post(f'/api/notes/{nid}/database', json={'version': version, 'initial_view': initial_view})


def test_six_initial_views_localized_once_and_old_client_keeps_the_legacy_defaults():
    c, _, _ = owner()
    assert c.get('/api/me').json()['database_initial_view'] is True
    kinds = {'table', 'list', 'board', 'gallery', 'calendar', 'timeline'}
    for kind in sorted(kinds):
        language = 'en' if kind == 'list' else 'ru'
        created = c.post('/api/databases', json={'title': 'Мои планы', 'initial_view': kind},
                         headers={'x-drg-language': language})
        assert created.status_code == 200, created.text
        path = '/api/databases/' + created.json()['id']
        data = c.get(path).json()
        assert data['title'] == 'Мои планы'
        assert data['views'][0]['type'] == kind
        views = {v['id']: v for v in data['views']}
        assert len(data['views']) == 6 and views.keys() == kinds
        assert views['board']['group_by'] == 'status'
        assert views['timeline']['date_by'] == views['calendar']['date_by'] == 'date'
        assert views['list']['name'] == ('List' if language == 'en' else 'Список')
        properties = {p['id']: p for p in data['properties']}
        assert properties['tags']['options'][-1] == ('Archive' if language == 'en' else 'Архив')
        assert properties['status']['options'][1] == ('In progress' if language == 'en' else 'В работе')
        assert c.put(path, json={key: data[key] for key in ('properties', 'views', 'version')}).status_code == 200
    assert c.post('/api/databases', json={'title': 'Bad', 'initial_view': 'text'}).status_code == 422
    old = c.post('/api/databases', json={'title': 'Legacy'}).json()['id']
    data = c.get('/api/databases/' + old).json()
    assert data['properties'] == DEFAULT_PROPERTIES and data['views'] == DEFAULT_VIEWS
    assert len(data['views']) == 5 and 'Архив' not in data['properties'][-1]['options']


def test_blank_subpage_converts_in_place_and_survives_copy_trash_and_backup():
    c, _, _ = owner()
    parent = page(c, blocks=[])
    child = c.post('/api/notes/' + parent['id'] + '/subpages', json={'version': 1, 'title': 'Цели'}).json()['page']
    assert child['can_convert_to_database']
    nid = child['id']
    assert c.patch('/api/notes/' + nid, json={'favorite': True}).status_code == 200
    assert convert(c, nid, initial_view='calendar').json() == {'id': nid}
    after = c.get('/api/notes/' + nid).json()
    assert after['version'] == 2 and after['kind'] == 'database' and after['favorite']
    assert not after['can_convert_to_database']
    for key in ('id', 'title', 'body', 'blocks', 'icon', 'cover', 'position', 'parent_id', 'space_id', 'role', 'manage'):
        assert after[key] == child[key]
    assert len(c.get('/api/notes').json()) == 2
    for url in ('/api/notes', '/api/notes?catalog=true'):
        assert all('can_convert_to_database' not in n for n in c.get(url).json())
    assert convert(c, nid).status_code == convert(c, nid, 2).status_code == 409
    data = c.get('/api/databases/' + nid).json()
    assert data['views'][0]['id'] == 'calendar'
    assert c.post('/api/databases/' + nid + '/records',
                  json={'title': 'Май', 'properties': {'tags': ['Архив']}}).status_code == 200
    clone = c.post('/api/notes/' + nid + '/duplicate').json()['id']
    assert c.get('/api/databases/' + clone).json()['views'] == data['views']
    assert c.delete('/api/notes/' + nid).status_code == 200
    assert c.post('/api/notes/' + nid + '/restore').status_code == 200
    assert c.get('/api/databases/' + nid).json()['records'][0]['properties'] == {'tags': ['Архив']}
    saved = backup(c)
    assert c.post('/api/admin/backups/restore', content=saved, headers=headers()).status_code == 200
    with m.db() as db:
        assert json.loads(db.execute('SELECT views FROM note_databases WHERE note_id=?', (nid,)).fetchone()[0]) == data['views']


def test_conversion_requires_a_fresh_version_and_rejects_unsaved_fields():
    c, _, _ = owner()
    nid = page(c)['id']
    path = '/api/notes/' + nid
    for payload in ({'version': 1}, {'initial_view': 'list'}, {'version': 1, 'initial_view': 'invalid'},
                    {'version': 1, 'initial_view': 'table', 'title': 'Changed'}):
        assert c.post(path + '/database', json=payload).status_code == 422
    assert convert(client(), nid).status_code == 401
    assert c.post(path + '/database', json={'version': 1, 'initial_view': 'board'},
                  headers={'x-csrf-token': 'invalid'}).status_code == 403
    assert c.put(path, json={'title': 'Заполнено', 'body': 'Другая вкладка', 'version': 1}).status_code == 200
    assert convert(c, nid).status_code == 409
    assert c.get(path).json()['body'] == 'Другая вкладка'
    assert c.put(path, json={'title': 'Пусто', 'body': '', 'version': 2}).status_code == 200
    assert convert(c, nid, 3).status_code == 409
    assert c.get(path).json()['kind'] == 'page'


def test_title_only_autosaves_preserve_identity_history_and_the_last_title():
    c, _, _ = owner()
    nid = page(c)['id']
    path = '/api/notes/' + nid
    for version, title in enumerate(('Планы', 'Планы на год'), 1):
        r = c.put(path, json={'version': version, 'title': title, 'body': '',
                              'blocks': [{'id': 'empty', 'type': 'paragraph', 'content': []}]})
        assert r.status_code == 200 and r.json()['can_convert_to_database']
    history = c.get(path + '/history').json()
    assert len(history) == 2
    assert convert(c, nid, 2).status_code == 409
    assert convert(c, nid, 3).json()['id'] == nid
    assert c.get(path).json()['title'] == 'Планы на год'
    assert c.get(path + '/history').json() == history


def test_nonempty_and_styled_blocks_cannot_be_hidden_even_with_empty_markdown():
    c, _, _ = owner()
    paragraph = {'id': 'blank', 'type': 'paragraph', 'props': {'textAlignment': 'left', 'title': '',
                 'backgroundColor': 'default', 'textColor': 'default', 'description': '', 'url': ''},
                 'children': [], 'content': []}
    for blocks in ([{'type': 'divider'}], [{'type': 'heading'}], [paragraph, {'type': 'paragraph'}],
                   [dict(paragraph, props={'textColor': 'red'})], [dict(paragraph, content='Text')],
                   [dict(paragraph, props={'description': 'Keep'})], [dict(paragraph, props={'url': 'https://example.org'})],
                   [dict(paragraph, children=[{'type': 'paragraph', 'content': 'Nested'}])]):
        original = page(c, blocks=blocks)
        assert not original['can_convert_to_database']
        assert convert(c, original['id']).status_code == 409
        assert c.get('/api/notes/' + original['id']).json()['blocks'] == blocks
    assert convert(c, page(c, body='Markdown')['id']).status_code == 409
    for blocks in ([], [paragraph], None):
        original = page(c, blocks=blocks)
        assert original['can_convert_to_database']
        assert convert(c, original['id']).status_code == 200
        assert not c.get('/api/notes/' + original['id']).json()['blocks']


def test_recheck_attachments_shares_children_comments_history_and_records_at_write_time():
    c, _, _ = owner()
    files, public, parent, discussion, history, live = (page(c)['id'] for _ in range(6))
    attachment = c.post('/api/notes/' + files + '/files?name=keep.txt', content=b'pending').json()
    share(c, public, 'public')
    child = page(c, parent_id=parent)
    assert c.delete('/api/notes/' + child['id']).status_code == 200
    assert c.post('/api/notes/' + discussion + '/comments', json={'body': 'Сохранить'}).status_code == 200
    with m.db() as db:
        db.execute('INSERT INTO note_revisions VALUES(?,?,?,?,?,?)', ('older', history, 'Old', 'Text', None, m.now()))
        db.execute('INSERT INTO collaborative_docs VALUES(?,?,?,?)', (live, b'state', 'epoch', m.now()))
    base = c.post('/api/databases', json={'title': 'Legacy'}).json()['id']
    record = c.post('/api/databases/' + base + '/records', json={'title': 'Row'}).json()['id']
    for nid in (files, public, parent, discussion, history, live, base, record):
        before = c.get('/api/notes/' + nid).json()
        assert not before['can_convert_to_database']
        assert convert(c, nid, before['version']).status_code == 409
        assert c.get('/api/notes/' + nid).json() == before
    assert c.get(attachment['url']).content == b'pending'
    assert c.get('/api/databases/' + base).json()['views'] == DEFAULT_VIEWS


def test_only_owner_of_private_unlocked_unshared_page_can_convert():
    c, _, _ = owner()
    guest, _ = trusted_member(c)
    root = page(c)['id']
    child = page(c, parent_id=root)['id']
    assert convert(guest, child).status_code == 404
    invite(c, root, 'friend', 'editor')
    assert c.get('/api/notes/' + child).json()['federation_shared']
    assert convert(guest, child).status_code == 403
    assert convert(c, child).status_code == 409
    workspace = page(c, space_id=family(c))
    assert not workspace['can_convert_to_database']
    assert convert(c, workspace['id']).status_code == 409
    locked = page(c)['id']
    for mode in ('lock', 'temporary'):
        assert c.post('/api/notes/' + locked + '/lock', json={'mode': mode}).status_code == 200
        assert convert(c, locked).status_code == 423


def test_an_empty_import_is_not_a_new_page_even_after_disconnecting_notion():
    from tests.test_notion_sync_service import initialized, imported, CHILD
    c, session, _, service, _ = initialized()
    identity, mapping = imported(service, session)
    nid = mapping[CHILD]
    linked = c.get('/api/notes/' + nid).json()
    assert not linked['can_convert_to_database']
    assert convert(c, nid, linked['version']).status_code == 423
    root = service.status(session['user_id'])['roots'][0]
    service.action(session['user_id'], identity, 'disconnect', root['version'])
    detached = c.get('/api/notes/' + nid).json()
    assert detached['role'] == 'editor' and not detached['can_convert_to_database']
    assert convert(c, nid, detached['version']).status_code == 409


def test_concurrent_conversion_and_edit_commit_exactly_one_result():
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    c, _, _ = owner()
    nid = page(c)['id']
    path = '/api/notes/' + nid
    gate = Barrier(2)

    def edit():
        gate.wait(timeout=5)
        return c.put(path, json={'version': 1, 'title': 'Edit', 'body': 'Keep this text'})

    with ThreadPoolExecutor(max_workers=1) as pool:
        other = pool.submit(edit)
        gate.wait(timeout=5)
        converted = convert(c, nid)
        edited = other.result(timeout=15)
    assert sorted([converted.status_code, edited.status_code]) == [200, 409]
    saved = c.get(path).json()
    assert saved['version'] == 2
    if edited.status_code == 200:
        assert saved['body'] == 'Keep this text' and saved['kind'] == 'page'
        assert c.get('/api/databases/' + nid).status_code == 404
    else:
        assert not saved['body'] and saved['kind'] == 'database'
        assert c.get('/api/databases/' + nid).json()['views'][0]['type'] == 'list'
