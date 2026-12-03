from app.retention import cleanup
from tests.test_file_sharing_limits import confirm, link
from tests.test_files_trash import folder, ok, row, upload
from tests.test_security import client, m, owner, reset
from tests.test_widgets import enable


def headers(proof):
    return {'X-DRG-File-Placement': proof}


def placement(client, parent, *items):
    return ok(client.post('/api/files/placement-preview', json={'parent_id': parent, 'items': list(items)}))


def timed_folder(client, folder, **options):
    _, share = confirm(client, folder, {'mode': 'public', 'duration': 2, 'unit': 'minutes', 'auto_delete': True, **options})
    return share


def test_folder_import_confirmation_covers_the_files_and_all_subfolders():
    c, _, _ = owner()
    enable(c, 'files')
    root = folder(c)
    share = timed_folder(c, root)
    contents = [{'parent': 'nested/deep', 'name': 'entry.txt'}]
    selection = {'kind': 'folder-import', 'name': 'imported', 'folders': ['nested/deep', 'empty'], 'files': contents}
    preview = placement(c, root['id'], selection)
    assert preview['delete_at'] == share['expires']
    assert ok(c.get('/api/files', params={'parent_id': root['id']}))['items'] == []
    body = {key: value for key, value in selection.items() if key != 'kind'} | {'parent_id': root['id']}
    confirmation = headers(preview['confirmations'][0])
    assert c.post('/api/files/folder-import', json=body | {'files': []}, headers=confirmation).status_code == 409
    result = ok(c.post('/api/files/folder-import', json=body, headers=confirmation))
    target = result['folders']['nested/deep']
    upload_headers = headers(result['file_confirmations'][0]) | {'X-Folder-Upload-Token': result['upload_token']}
    path = '/api/files/upload'
    assert c.post(path, params={'parent_id': target, 'name': 'different.txt'}, content=b'data', headers=upload_headers).status_code == 409
    fresh = ok(c.post(path, params={'parent_id': target, 'name': 'entry.txt'}, content=b'data', headers=upload_headers))
    assert row(fresh['id'])['deleted'] is None
    cleanup(m.db, share['expires'] + 1)
    for fid in [root['id'], fresh['id'], *result['folders'].values()]:
        assert row(fid)['deleted'] is not None


def test_move_rechecks_the_plan_and_preserves_a_later_confirmed_date():
    c, _, _ = owner()
    enable(c, 'files')
    root = folder(c)
    timed = timed_folder(c, root)
    source = folder(c, 'Move')
    fresh = upload(c, 'unscheduled.txt', parent=source['id'])
    late = upload(c, 'later.txt', parent=source['id'])
    later = timed_folder(c, late, duration=5)
    spec = {'items': [{'id': source['id'], 'version': source['version']}], 'parent_id': root['id']}
    first = ok(c.post('/api/files/move-preview', json=spec))
    assert first['delete_dates'] == [timed['expires'], later['expires']]
    third = upload(c, 'another.txt', parent=source['id'])
    assert c.post('/api/files/move', json=spec, headers=headers(first['confirmation'])).status_code == 409
    assert row(source['id'])['parent_id'] is None
    second = ok(c.post('/api/files/move-preview', json=spec))
    ok(c.post('/api/files/move', json=spec, headers=headers(second['confirmation'])))
    assert row(source['id'])['parent_id'] == root['id']
    cleanup(m.db, timed['expires'] + 1)
    assert row(fresh['id'])['deleted'] is not None and row(third['id'])['deleted'] is not None
    assert row(late['id'])['deleted'] is None and row(root['id'])['deleted'] is None
    cleanup(m.db, later['expires'] + 1)
    assert row(late['id'])['deleted'] is not None and row(root['id'])['deleted'] is not None


def test_guest_upload_is_scoped_and_an_expiring_link_alone_does_not_schedule_files():
    c, _, _ = owner()
    enable(c, 'files')
    root = folder(c, 'Shared')
    ordinary = folder(c, 'Ordinary')
    link(c, ordinary, duration=1, unit='minutes')
    assert placement(c, ordinary['id'], {'kind': 'file', 'name': 'guest.txt'})['delete_at'] is None
    share = timed_folder(c, root, permission='edit')
    guest = client()
    prefix = '/api/shared-files/' + share['token']
    csrf = ok(guest.post(prefix+'/edit-session'))['csrf']
    guest.headers['x-csrf-token'] = csrf
    body = {'parent_id': root['id'], 'items': [{'kind': 'file', 'name': 'guest.txt'}]}
    assert guest.post(prefix+'/placement-preview', json=body | {'parent_id': ordinary['id']}).status_code == 404
    preview = ok(guest.post(prefix+'/placement-preview', json=body))
    given = headers(preview['confirmations'][0])
    assert c.post('/api/files/upload', params={'name': 'guest.txt', 'parent_id': root['id']}, content=b'guest', headers=given).status_code == 409
    fresh = ok(guest.post(prefix+'/upload', params={'parent_id': root['id'], 'name': 'guest.txt'}, content=b'guest', headers=given))
    cleanup(m.db, share['expires'] + 1)
    assert row(fresh['id'])['deleted'] is not None
