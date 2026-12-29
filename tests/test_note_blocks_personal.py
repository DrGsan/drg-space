"""Block transfers must use the live document for shared personal pages."""
import base64
import json

import pytest

from tests.test_security import owner, reset
from tests.test_note_blocks import initialize, move, page, paragraph, stored
from tests.test_note_members import invite, trusted_member
from tests.test_social import hello, next_event
from app import main as m
from app.collaboration import load_doc, project


def test_guest_move_updates_both_live_personal_pages_and_hides_private_parent():
    c, _, _ = owner()
    guest, _ = trusted_member(c)
    parent = page(c, 'Private parent')
    source = c.post('/api/notes', json={'title': 'Source', 'parent_id': parent['id'],
                                       'blocks': [paragraph('moved', 'First block')]}).json()
    target = page(c, 'Target', [paragraph('stay', 'Existing text')])
    for note in (source, target):
        invite(c, note['id'], 'friend')
    source, doc, epoch = initialize(c, source)
    with c.websocket_connect('/api/live/notes/'+source['id']) as ws:
        hello(ws, c, 912)
        assert next_event(ws, 'sync')['epoch'] == epoch
        response = move(guest, source, target, ['moved'])
        assert response.status_code == 200, response.text
        update = next_event(ws, 'update')
        assert update['epoch'] == epoch
        doc.apply_update(base64.b64decode(update['update']))
    result = response.json()
    assert result['source']['parent_id'] is None
    assert [b['id'] for b in result['target']['blocks']] == ['stay', 'moved']
    saved = stored([source['id'], target['id']])
    for name in ('source', 'target'):
        note = result[name]
        assert note['shared_personal'] and note['federation_shared'] and note['external']
        assert note['role'] == 'editor' and not note['manage']
        expected = tuple(note[key] for key in ('title', 'body', 'blocks'))
        state = saved[note['id']][2][0]
        assert project(load_doc(state['state']), m.fail) == expected
        if name == 'source':
            assert state['epoch'] == epoch and project(doc, m.fail) == expected


def test_personal_move_rejects_mixed_modes_and_different_owners_in_both_directions():
    c, _, _ = owner()
    guest, _ = trusted_member(c)
    private = page(c, 'Private', [paragraph('private', 'Private text')])
    shared = page(c, 'Shared', [paragraph('shared', 'Shared text')])
    other = page(guest, 'Other owner', [paragraph('other', 'Other text')])
    invite(c, shared['id'], 'friend')
    invite(guest, other['id'], 'owner')
    before = stored([n['id'] for n in (private, shared, other)])
    for destination, identity in ((private, 'private'), (other, 'other')):
        assert move(c, shared, destination, ['shared']).status_code == 422
        assert move(c, destination, shared, [identity]).status_code == 422
        assert stored(before) == before


@pytest.mark.parametrize('stale', ['source', 'target'])
def test_personal_move_after_revocation_checks_both_crdt_projections(stale):
    c, _, _ = owner()
    guest, _ = trusted_member(c)
    uid = guest.get('/api/me').json()['id']
    notes = {}
    for key in ('source', 'target'):
        note = page(c, key, [paragraph(key, 'Original text')])
        invite(c, note['id'], 'friend')
        notes[key], _, _ = initialize(c, note)
        assert c.delete('/api/notes/'+note['id']+'/members/'+uid).status_code == 200
    with m.db() as db:
        db.execute('UPDATE notes SET blocks=? WHERE id=?',
                   (json.dumps([paragraph(stale, 'Stale content')]), notes[stale]['id']))
    before = stored([n['id'] for n in notes.values()])
    assert move(c, notes['source'], notes['target'], ['source']).status_code == 409
    assert stored(before) == before
