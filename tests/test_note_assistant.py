import json

import httpx
import pytest

from tests.test_security import member, note, owner, reset, share
from app import main
from app.modules import note_assistant as ai

ROOT = '/api/notes-assistant'
ADMIN = '/api/admin/notes-assistant'


def account_id(client):
    return client.get('/api/me').json()['id']


def ref(page):
    return {key: page[key] for key in ('id', 'version')}


def changes(**kwargs):
    return ai.Changes(**dict.fromkeys(ai.Changes.model_fields) | kwargs)


def reply(intent, **kwargs):
    return ai.Reply(intent=intent, message='Assistant reply', changes=changes(**kwargs))


def suggest(client, **kwargs):
    response = client.post(ROOT + '/propose', json={'prompt': 'Synthetic instruction', **kwargs})
    assert response.status_code == 200, response.text
    return response.json()


def configure(client, uid):
    response = client.put(ADMIN, json={'user_ids': [] if uid is None else [uid]})
    assert response.status_code == 200, response.text


@pytest.fixture
def active(monkeypatch):
    monkeypatch.setenv('OPENAI_API_KEY', 'synthetic-key-for-local-tests')
    client, _, _ = owner()
    configure(client, account_id(client))
    return client


def account_settings(uid):
    return f'/api/admin/users/{uid}/notes-assistant'


def test_account_switch_preserves_other_grants_and_clears_only_the_revoked_draft(active, monkeypatch):
    first, _ = member(active, 'first-assistant')
    second, _ = member(active, 'second-assistant')
    owner_id, first_id, second_id = map(account_id, (active, first, second))
    with main.db() as c:
        ai.write(c, ai.CONFIG, {'user_id': owner_id, 'generation': 'legacy'})

    assert active.get(account_settings(owner_id)).json() == {'configured': True, 'enabled': True}
    assert active.get(account_settings(first_id)).json() == {'configured': True, 'enabled': False}
    assert first.get(account_settings(first_id)).status_code == 403
    assert first.put(account_settings(second_id), json={'enabled': True}).status_code == 403

    first_path = account_settings(first_id)
    assert active.put(first_path, json={'enabled': 'true'}).status_code == 422
    assert active.put(first_path, json={'enabled': True}).json() == {'configured': True, 'enabled': True}
    assert second.get(ROOT).json() == {'enabled': False}
    assert first.get('/api/me').json()['notes_assistant_enabled']
    newcomer, _ = member(active, 'new-assistant')
    assert active.get(account_settings(account_id(newcomer))).json()['enabled'] is False

    monkeypatch.setattr(ai, 'proposal', lambda *args, **kwargs: reply('create', title='Draft', append='Text'))
    first_draft = suggest(first)['draft']
    owner_draft = suggest(active)['draft']
    assert active.put(first_path, json={'enabled': True}).status_code == 200
    with main.db() as c:
        before = ai.grants(ai.setting(c, ai.CONFIG))
        assert before[owner_id] == 'legacy'
        assert ai.setting(c, ai.draft_key(first_id))['id'] == first_draft['id']

    assert active.put(first_path, json={'enabled': False}).json() == {'configured': True, 'enabled': False}
    assert first.get(ROOT).json() == {'enabled': False}
    with main.db() as c:
        assert ai.grants(ai.setting(c, ai.CONFIG)) == {owner_id: before[owner_id]}
        assert ai.setting(c, ai.draft_key(first_id)) == {}
        assert ai.setting(c, ai.draft_key(owner_id))['id'] == owner_draft['id']


def test_delegated_assistant_switch_respects_administration_permissions(active):
    manager, _ = member(active, 'assistant-manager')
    target, _ = member(active, 'assistant-target')
    uid = account_id(manager)
    with main.db() as c:
        c.execute("UPDATE users SET role='admin' WHERE id=?", (uid,))

    target_path = account_settings(account_id(target))
    protected_path = account_settings(account_id(active))
    assert manager.get(target_path).status_code == 423
    assert manager.post('/api/admin/access/unlock', json={'password': 'Friend-password-123'}).status_code == 200
    assert manager.get(protected_path).status_code == 403
    assert manager.put(protected_path, json={'enabled': False}).status_code == 403
    assert manager.put(account_settings(uid), json={'enabled': True}).status_code == 403
    assert manager.put(target_path, json={'enabled': True}).json() == {'configured': True, 'enabled': True}
    assert target.get(ROOT).json() == {'enabled': True}
    assert active.get(ROOT).json() == {'enabled': True}


def test_create_preview_cancel_apply_and_prevent_replay(active, monkeypatch):
    monkeypatch.setattr(ai, 'proposal', lambda *a, **kw: reply('create', title='Draft', icon='📝', cover='forest', append='First.\nSecond.'))
    preview = suggest(active)
    assert active.get('/api/notes').json() == []
    assert active.delete(ROOT + '/draft/' + preview['draft']['id']).status_code == 200
    payload = {'draft': preview['draft']}
    assert active.post(ROOT + '/apply', json=payload).status_code == 409
    payload['draft'] = suggest(active)['draft']
    response = active.post(ROOT + '/apply', json=payload)
    assert response.status_code == 200, response.text
    saved = active.get('/api/notes/' + response.json()['id']).json()
    assert saved['title'] == 'Draft' and saved['icon'] == '📝' and saved['cover'] == 'forest'
    assert [b['content'][0]['text'] for b in saved['blocks']] == ['First.', 'Second.']
    assert active.post(ROOT + '/apply', json=payload).status_code == 409
    assert len(active.get('/api/notes').json()) == 1


def test_assistant_saves_native_formatting_and_preserves_old_blocks(active, monkeypatch):
    first = ai.rich_paragraph('Existing contents')
    page = active.post('/api/notes', json={'title': 'Guide', 'body': 'Existing contents', 'blocks': [first]}).json()
    command = 'if command -v brew >/dev/null; then\n  brew install --cask fixture-app\nfi'
    formatted = [
        ai.NoteBlock(type='heading', content='Installation', level=2, language=None),
        ai.NoteBlock(type='numberedListItem', content=[ai.NoteRun(text='Open ', style=None), ai.NoteRun(text='Terminal', style='bold')], level=None, language=None),
        ai.NoteBlock(type='numberedListItem', content='Run the command', level=None, language=None),
        ai.NoteBlock(type='codeBlock', content=command, level=None, language='bash'),
        ai.NoteBlock(type='bulletListItem', content=[ai.NoteRun(text='Check ', style=None), ai.NoteRun(text='--version', style='code')], level=None, language=None),
    ]
    monkeypatch.setattr(ai, 'proposal', lambda *a, **kw: reply('edit', append=formatted))
    preview = suggest(active, target=ref(page), include_target_text=True)
    assert preview['formatted'] == '## Installation\n\n1. Open **Terminal**\n\n1. Run the command\n\n```bash\n' + command + '\n```\n\n- Check `--version`'
    result = active.post(ROOT + '/apply', json={'draft': preview['draft']})
    assert result.status_code == 200, result.text
    saved = active.get('/api/notes/' + page['id']).json()
    assert result.json()['updated_blocks'] == [block['id'] for block in saved['blocks'][1:]]
    assert saved['body'] == 'Existing contents\n\n' + preview['formatted']
    assert saved['blocks'][0] == first
    assert [block['type'] for block in saved['blocks'][1:]] == [block.type for block in formatted]
    assert saved['blocks'][2]['content'][1]['styles'] == {'bold': True}
    assert saved['blocks'][4]['props'] == {'language': 'bash'} and saved['blocks'][4]['content'] == command
    assert saved['blocks'][5]['content'][1]['styles'] == {'code': True}

    unsafe = ai.NoteBlock(type='paragraph', content='[open](/api/notes/another_note/files/private_file)', level=None, language=None)
    monkeypatch.setattr(ai, 'proposal', lambda *a, **kw: reply('edit', append=[unsafe]))
    denied = active.post(ROOT + '/propose', json={'prompt': 'Add something', 'target': ref(saved)})
    assert denied.status_code == 502
    assert active.get('/api/notes/' + page['id']).json()['version'] == saved['version']


def test_assistant_cover_search_uses_editable_note_and_versioned_selection(active, monkeypatch):
    from tests.test_widgets import image_bytes
    from app.modules import note_assets

    page = active.get('/api/notes/' + note(active)).json()
    path = '/api/notes/' + page['id']
    page = active.patch(path, json={'cover': 'forest', 'version': page['version']}).json()
    focus = [['mountain', 'mountains'], ['lake']]
    cover = ai.Reply(intent='find_cover', message='', changes=changes(), cover_query='mountain lake panorama', cover_focus=focus)
    monkeypatch.setattr(ai, 'proposal', lambda *a, **kw: cover)
    assert suggest(active, target=ref(page)) == {'cover_query': 'mountain lake panorama', 'cover_focus': focus, 'draft': None}
    assert 'cover_query' not in suggest(active)
    cover.cover_focus = [['filetype:bitmap']]
    assert active.post(ROOT + '/propose', json={'prompt': 'Find a cover', 'target': ref(page)}).status_code == 502

    attribution = {'author': 'Fixture photographer', 'license': 'CC BY 4.0', 'source_url': 'https://commons.wikimedia.org/wiki/File:Test'}
    token = main.tokens.encode('note-cover', 'fixture', main.now() + 300, owner=account_id(active), provider='commons',
                               url='https://upload.wikimedia.org/test.png', attribution=attribution)
    downloads = []

    async def download(grant):
        downloads.append(grant['url'])
        return image_bytes()

    monkeypatch.setattr(note_assets, 'selected_cover', download)
    assert active.post(path + '/select-cover', json={'token': token, 'assistant_version': page['version'] + 1}).status_code == 409
    assert downloads == []
    updated = active.post(path + '/select-cover', json={'token': token, 'assistant_version': page['version']})
    assert updated.status_code == 200, updated.text
    assert updated.json()['cover_attribution'] == attribution
    previous = active.get(path + '/history').json()[0]['id']
    restored = active.post(path + '/history/' + previous + '/restore', params={'version': updated.json()['version']})
    assert restored.json()['cover'] == 'forest'
    share(active, page['id'], 'public')
    assert active.post(path + '/select-cover', json={'token': token, 'assistant_version': restored.json()['version']}).status_code == 404
    assert len(downloads) == 1


def test_edit_preserves_rich_blocks_and_rejects_changed_version(active, monkeypatch):
    paragraph = ai.rich_paragraph('Original sentence')
    block = {'type': 'codeBlock', 'id': 'code', 'props': {'language': 'python'}, 'content': 'print(1)', 'children': []}
    page = active.post('/api/notes', json={'title': 'Original', 'body': 'Original sentence\n\n```python\nprint(1)\n```', 'blocks': [paragraph, block]}).json()
    monkeypatch.setattr(ai, 'proposal', lambda *a, **kw: reply('edit', title='Renamed', cover='mountains', replace_before='Original sentence', replace_after='Updated sentence'))
    preview = suggest(active, target=ref(page), include_target_text=True)
    assert preview['before'] == {'title': 'Original', 'cover': ''}
    assert active.get('/api/notes/' + page['id']).json()['title'] == 'Original'
    data = {'draft': preview['draft']}
    data['draft']['changes']['title'] = 'Tampered'
    assert active.post(ROOT + '/apply', json=data).status_code == 409
    data['draft']['changes']['title'] = 'Renamed'
    response = active.post(ROOT + '/apply', json=data)
    assert response.status_code == 200, response.text
    saved = active.get('/api/notes/' + page['id']).json()
    assert saved['version'] == page['version'] + 1
    assert saved['title'] == 'Renamed' and saved['cover_url'].endswith('/mountains.webp')
    assert saved['blocks'][0]['id'] == paragraph['id'] and saved['blocks'][0]['content'][0]['text'] == 'Updated sentence'
    assert saved['blocks'][1] == block
    monkeypatch.setattr(ai, 'proposal', lambda *a, **kw: reply('edit', title='Assistant title'))
    stale = suggest(active, target=ref(saved))
    result = active.put('/api/notes/' + page['id'], json={'title': 'Manual edit', 'body': saved['body'], 'blocks': saved['blocks'], 'version': saved['version']})
    assert result.status_code == 200, result.text
    assert active.post(ROOT + '/apply', json={'draft': stale['draft']}).status_code == 409
    assert active.get('/api/notes/' + page['id']).json()['title'] == 'Manual edit'


def test_addition_recovers_from_invalid_replacement_and_can_be_restored(active, monkeypatch):
    old = 'Install the authenticator application.'
    styled = ai.rich_paragraph(old)
    styled['content'][0]['styles'] = {'bold': True}
    page = active.post('/api/notes', json={'title': 'Key setup', 'body': '**' + old + '**', 'blocks': [styled]}).json()
    appearance = active.patch('/api/notes/' + page['id'], json={'icon': '📚', 'cover': 'forest', 'version': page['version']})
    assert appearance.status_code == 200, appearance.text
    page = active.get('/api/notes/' + page['id']).json()
    calls = []
    command = 'brew install --cask fixture-app'

    def generate(key, prompt, *, correction=False, timeout=ai.PROPOSAL_TIMEOUT, **kwargs):
        calls.append(correction)
        assert prompt == 'Add the Homebrew command' and 0 < timeout <= ai.PROPOSAL_TIMEOUT
        if not correction:
            return reply('edit', replace_before=old, replace_after=command)
        return reply('edit', append=command, title='Updated key setup', icon='💻', cover='mountains')

    monkeypatch.setattr(ai, 'proposal', generate)
    response = active.post(ROOT + '/propose', json={'prompt': 'Add the Homebrew command', 'target': ref(page), 'include_target_text': True})
    assert response.status_code == 200, response.text
    assert calls == [False, True] and 'append' in response.json()['fields']
    result = active.post(ROOT + '/apply', json={'draft': response.json()['draft']})
    assert result.status_code == 200, result.text
    path = '/api/notes/' + page['id']
    saved = active.get(path).json()
    assert saved['blocks'][0] == styled and saved['blocks'][1]['content'][0]['text'] == command
    assert (saved['title'], saved['icon'], saved['cover']) == ('Updated key setup', '💻', 'mountains')
    previous = active.get(path + '/history').json()[0]['id']
    details = active.get(path + '/history/' + previous).json()
    assert (details['title'], details['icon'], details['cover']) == ('Key setup', '📚', 'forest')
    restored = active.post(path + '/history/' + previous + '/restore', params={'version': saved['version']})
    assert restored.status_code == 200, restored.text
    note = restored.json()
    assert (note['title'], note['icon'], note['cover'], note['blocks']) == (page['title'], page['icon'], page['cover'], page['blocks'])

    monkeypatch.setattr(ai, 'proposal', lambda *a, **kw: reply('edit', icon='💻'))
    changed_icon = suggest(active, target=ref(note))
    assert active.post(ROOT + '/apply', json={'draft': changed_icon['draft']}).status_code == 200
    with_icon = active.get(path).json()
    monkeypatch.setattr(ai, 'proposal', lambda *a, **kw: reply('edit', append=command))
    added = suggest(active, target=ref(with_icon))
    assert active.post(ROOT + '/apply', json={'draft': added['draft']}).status_code == 200
    latest = active.get(path + '/history').json()[0]['id']
    assert active.get(path + '/history/' + latest).json()['icon'] == '💻'


def test_scopes_and_disabling(active, monkeypatch):
    guest, _ = member(active)
    foreign = guest.get('/api/notes/' + note(guest)).json()
    public = active.get('/api/notes/' + note(active)).json()
    share(active, public['id'], 'public')
    assert active.get(ROOT + '/pages').json() == {'items': []}
    assert guest.get(ROOT).json() == {'enabled': False}
    assert active.get('/api/me').json()['notes_assistant_enabled'] is True
    assert guest.get('/api/me').json()['notes_assistant_enabled'] is False
    assert guest.get(ROOT + '/pages/' + public['id']).status_code == 403
    assert guest.get(ADMIN).status_code == 403
    assert guest.post(ROOT + '/propose', json={'prompt': 'test'}).status_code == 403
    for unavailable in (foreign, public):
        assert active.get(ROOT + '/pages/' + unavailable['id']).status_code == 404
        for kind in ('target', 'source'):
            assert active.post(ROOT + '/context', json={kind: ref(unavailable)}).status_code == 404
    monkeypatch.setattr(ai, 'proposal', lambda *a, **kw: reply('create', title='Draft', append='Text'))
    preview = suggest(active)
    configure(active, account_id(guest))
    assert active.post(ROOT + '/apply', json={'draft': preview['draft']}).status_code == 403
    assert guest.get(ROOT).json() == {'enabled': True}
    assert active.get('/api/me').json()['notes_assistant_enabled'] is False
    assert guest.get('/api/me').json()['notes_assistant_enabled'] is True
    configure(active, None)
    assert guest.get(ROOT).json() == {'enabled': False}
    assert active.get('/api/notes/' + public['id']).status_code == 200


def test_legacy_grant_and_multi_account_selection_with_isolated_drafts(monkeypatch):
    monkeypatch.setenv('OPENAI_API_KEY', 'synthetic-key-for-local-tests')
    site_owner, _, _ = owner()
    members = [member(site_owner, f'fixture{i}')[0] for i in range(3)]
    accounts = [site_owner, *members]
    ids = [account_id(client) for client in accounts]
    with main.db() as c:
        ai.write(c, ai.CONFIG, {'user_id': ids[0], 'generation': 'legacy'})
    assert site_owner.get(ADMIN).json()['user_ids'] == ids[:1]
    assert site_owner.get(ROOT).json()['enabled']

    def select(requested):
        response = site_owner.put(ADMIN, json={'user_ids': requested})
        assert response.status_code == 200, response.text
        assert set(response.json()['user_ids']) == set(requested)
        assert set(site_owner.get(ADMIN).json()['user_ids']) == set(requested)
        for client, uid in zip(accounts, ids):
            expected = uid in requested
            assert client.get(ROOT).json()['enabled'] == expected
            assert client.get('/api/me').json()['notes_assistant_enabled'] == expected

    for selected in (ids[:3], [], ids[:1], ids[:3], ids):
        select(selected)
    newcomer, _ = member(site_owner, 'new-after-select-all')
    assert newcomer.get(ROOT).json() == {'enabled': False}
    assert newcomer.put(ADMIN, json={'user_ids': []}).status_code == 403
    assert site_owner.put(ADMIN, json={'user_ids': ['a' * 32]}).status_code == 404

    first, second = members[:2]
    private = second.get('/api/notes/' + note(second)).json()
    assert first.post(ROOT + '/context', json={'source': ref(private)}).status_code == 404
    monkeypatch.setattr(ai, 'proposal', lambda *args, **kw: reply('create', title='Personal draft', append='Text'))
    first_draft = suggest(first)['draft']
    second_draft = suggest(second)['draft']
    assert first.post(ROOT + '/apply', json={'draft': second_draft}).status_code == 409
    assert first.post(ROOT + '/apply', json={'draft': first_draft}).status_code == 200
    select(ids[:3])
    assert second.post(ROOT + '/apply', json={'draft': second_draft}).status_code == 200
    revoked = suggest(second)['draft']
    select(ids[:2])
    assert second.post(ROOT + '/apply', json={'draft': revoked}).status_code == 403
    select(ids)
    assert second.post(ROOT + '/apply', json={'draft': revoked}).status_code == 409
    monkeypatch.delenv('OPENAI_API_KEY')
    assert second.get(ROOT).json() == {'enabled': False}
    assert second.post(ROOT + '/propose', json={'prompt': 'test'}).status_code == 403


def test_delegated_administrator_can_manage_members_without_removing_owner_access(active):
    from tests.test_site_roles import administrator

    delegated, _ = administrator(active, 'assistant-admin')
    regular, _ = member(active, 'assistant-member')
    uid, owner_id = account_id(regular), account_id(active)
    assert [row['id'] for row in delegated.get(ADMIN).json()['users']] == [uid]
    assert delegated.put(ADMIN, json={'user_ids': [owner_id]}).status_code == 403
    assert delegated.put(ADMIN, json={'user_ids': [uid]}).status_code == 200
    assert set(active.get(ADMIN).json()['user_ids']) == {owner_id, uid}
    assert delegated.put(ADMIN, json={'user_ids': []}).status_code == 200
    assert active.get(ADMIN).json()['user_ids'] == [owner_id]


def test_notion_read_only_and_provider_failure_do_not_save(active, monkeypatch):
    imported = active.post('/api/notes', json={'title': 'Imported', 'body': 'Source text ![asset](https://private.invalid/image)'}).json()
    uid = account_id(active)
    with main.db() as c:
        stamp = main.now()
        c.execute('INSERT INTO notion_connections(id,user_id,kind,workspace_id,bot_id,payload,created,updated) VALUES(?,?,?,?,?,?,?,?)', ('test-conn', uid, 'personal', 'ws', 'bot', '{}', stamp, stamp))
        c.execute('INSERT INTO notion_roots(id,user_id,connection_id,notion_id,note_id,mode,payload,created,updated) VALUES(?,?,?,?,?,?,?,?,?)', ('test-root', uid, 'test-conn', 'root', imported['id'], 'duplex', '{}', stamp, stamp))
        c.execute('INSERT INTO notion_pages(id,user_id,root_id,notion_id,note_id,payload,updated,writable) VALUES(?,?,?,?,?,?,?,?)', ('test-page', uid, 'test-root', 'root', imported['id'], '{}', stamp, 1))
    assert active.post(ROOT + '/context', json={'target': ref(imported)}).status_code == 404
    option = active.get(ROOT + '/pages/' + imported['id'])
    assert option.status_code == 200
    assert option.json() == ref(imported) | {'title': 'Imported', 'read_only': True}
    ordinary = active.post('/api/notes', json={'title': 'Local'}).json()
    assert active.get(ROOT + '/pages/' + ordinary['id']).json() == ref(ordinary) | {'title': 'Local', 'read_only': False}
    seen = []

    def timeout(key, prompt, *, target, source, previous, history):
        seen.append((target, source))
        raise httpx.ReadTimeout('Provider secret error')

    monkeypatch.setattr(ai, 'proposal', timeout)
    response = active.post(ROOT + '/propose', json={'prompt': 'Use source', 'source': ref(imported)})
    assert response.status_code == 502 and 'secret' not in response.text
    assert seen == [(None, {'title': 'Imported', 'excerpt': 'Source text '})]
    assert len(active.get('/api/notes').json()) == 2
    monkeypatch.delenv('OPENAI_API_KEY')
    assert active.get(ROOT).json() == {'enabled': False}
    assert active.get('/api/me').json()['notes_assistant_enabled'] is False
    assert active.get('/api/notes').status_code == 200


def test_provider_request_opts_out_of_storage_and_uses_no_tools(monkeypatch):
    def handler(request):
        args = json.loads(request.content)
        assert request.url == 'https://api.openai.com/v1/responses'
        assert request.headers['Authorization'] == 'Bearer synthetic-key'
        assert args['store'] is False and 'tools' not in args
        assert args['text']['format']['strict'] is True
        context, instruction = args['input']
        assert json.loads(context['content']) == {'target': None, 'source': None, 'previous': None, 'history': []}
        assert instruction == {'role': 'user', 'content': 'Synthetic prompt'}
        text = reply('create', title='Synthetic', append='Sample').model_dump_json()
        return httpx.Response(200, json={'status': 'completed', 'output': [{'type': 'message', 'content': [{'type': 'output_text', 'text': text}]}]})

    client = httpx.Client
    monkeypatch.setattr(ai.httpx, 'Client', lambda **kw: client(transport=httpx.MockTransport(handler), **kw))
    assert ai.proposal('synthetic-key', 'Synthetic prompt', target=None, source=None).changes.title == 'Synthetic'


def test_simple_legacy_paragraphs_can_change_but_attachment_references_are_rejected(active, monkeypatch):
    old = 'Original sentence.'
    page = active.post('/api/notes', json={'title': 'Legacy', 'body': old}).json()
    monkeypatch.setattr(ai, 'proposal', lambda *a, **kw: reply('edit', append='/api/notes/another_note_id/files/another_file_id'))
    assert active.post(ROOT + '/propose', json={'prompt': 'Test', 'target': ref(page)}).status_code == 502
    monkeypatch.setattr(ai, 'proposal', lambda *a, **kw: reply('edit', replace_before=old, replace_after='Updated sentence'))
    preview = suggest(active, target=ref(page), include_target_text=True)
    assert active.post(ROOT + '/apply', json={'draft': preview['draft']}).status_code == 200
    assert active.get('/api/notes/' + page['id']).json()['body'] == 'Updated sentence'


def test_read_and_revise_draft_then_rewrite_existing_note(active, monkeypatch):
    image = {'id': 'image', 'type': 'image', 'props': {'url': 'https://example.invalid/fixture.png'}}
    child_id = active.post('/api/notes', json={'title': 'Child'}).json()['id']
    shortcut = {'id': 'child', 'type': 'pageLink', 'props': {'pageId': child_id, 'title': 'Child'}}
    old = 'Original paragraph about a fictional park.'
    page = active.post('/api/notes', json={'title': 'Local', 'body': old,
        'blocks': [ai.rich_paragraph(old), image, shortcut]}).json()
    with main.db() as c:
        c.execute('UPDATE notes SET parent_id=? WHERE id=?', (page['id'], child_id))
    payload = {'prompt': 'Read this', 'target': ref(page), 'include_target_text': True}
    monkeypatch.setattr(ai, 'proposal', lambda *a, **kw: reply('answer', rewrite='This must never be saved'))
    read = active.post(ROOT + '/propose', json=payload)
    assert read.json() == {'message': 'Assistant reply', 'draft': None}
    assert active.get('/api/notes/' + page['id']).json()['version'] == page['version']

    monkeypatch.setattr(ai, 'proposal', lambda *a, **kw: reply('edit', rewrite='New paragraph.'))
    first = suggest(active, target=ref(page), include_target_text=True)
    assert first['fields'] == ['rewrite'] and first['retains_attachments'] is True

    def refine(key, prompt, *, target, source, previous, history):
        assert previous['intent'] == 'edit' and previous['changes']['rewrite'] == 'New paragraph.'
        assert history == [{'role': 'user', 'text': 'Rewrite the whole note'}]
        return reply('edit', rewrite=[
            ai.NoteBlock(type='heading', content='Revised first paragraph.', level=2, language=None),
            ai.NoteBlock(type='bulletListItem', content='Revised second paragraph.', level=None, language=None),
        ])

    monkeypatch.setattr(ai, 'proposal', refine)
    final = suggest(active, target=ref(page), include_target_text=True, previous=first['draft'],
                    history=[{'role': 'user', 'text': 'Rewrite the whole note'}])
    assert active.post(ROOT + '/apply', json={'draft': first['draft']}).status_code == 409
    assert active.get('/api/notes/' + page['id']).json()['body'] == old
    saved = active.post(ROOT + '/apply', json={'draft': final['draft']})
    assert saved.json()['id'] == page['id']
    rewritten = active.get('/api/notes/' + page['id']).json()
    assert 'fictional park' not in rewritten['body'] and 'Revised second paragraph' in rewritten['body']
    assert [block['id'] for block in rewritten['blocks'][-2:]] == ['image', 'child']
    assert [block['type'] for block in rewritten['blocks'][:2]] == ['heading', 'bulletListItem']
    assert active.get('/api/notes/' + child_id).json()['parent_id'] == page['id']
    with main.db() as c:
        assert c.execute('SELECT body FROM note_revisions WHERE note_id=?', (page['id'],)).fetchone()[0] == old


def test_create_from_chat_on_existing_note_keeps_the_original(active, monkeypatch):
    original = active.get('/api/notes/' + note(active)).json()
    monkeypatch.setattr(ai, 'proposal', lambda *a, **kw: reply('create', title='Separate note', append='Separate text'))
    preview = suggest(active, target=ref(original), include_target_text=True)
    assert preview['draft']['target'] is None
    result = active.post(ROOT + '/apply', json={'draft': preview['draft']})
    assert result.status_code == 200 and result.json()['id'] != original['id']
    assert active.get('/api/notes/' + original['id']).json()['version'] == original['version']


def test_refining_a_new_draft_stays_a_creation(active, monkeypatch):
    original = active.get('/api/notes/' + note(active)).json()
    monkeypatch.setattr(ai, 'proposal', lambda *a, **kw: reply('create', title='Book shelf', append='Long first version.'))
    first = suggest(active, target=ref(original))
    monkeypatch.setattr(ai, 'proposal', lambda *a, **kw: reply('edit', rewrite='Short version.'))
    final = suggest(active, target=ref(original), previous=first['draft'])
    assert final['draft']['target'] is None
    assert final['draft']['changes']['title'] == 'Book shelf'
    assert final['draft']['changes']['append'] == 'Short version.'
    result = active.post(ROOT + '/apply', json={'draft': final['draft']})
    assert result.status_code == 200 and result.json()['id'] != original['id']
    assert active.get('/api/notes/' + original['id']).json()['version'] == original['version']
