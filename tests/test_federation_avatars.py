"""Profile thumbnails traverse the authenticated federation channel only."""
import json
from uuid import uuid4

from app.avatar_presets import artwork
from app.data_crypto import media_store
from app.federation.avatars import PATH
from app.federation.identity import FederationError
from tests.test_federation_messages import peers
from tests.test_federation_runtime import databases


def test_federated_contact_avatar_tracks_current_profile_and_friendship(peers, monkeypatch):
    viewer, friend = peers
    address = f'/api/federation/contacts/{friend.device.server_id}/{friend.uid}/avatar'

    def avatar(profile):
        with friend.db.connection() as c:
            c.execute('UPDATE users SET settings=? WHERE id=?', (json.dumps({'profile': profile}), friend.uid))

    assert viewer.client.get(address).status_code == 404
    avatar({'avatar_preset': 'nature-2'})
    image = viewer.client.get(address)
    assert image.status_code == 200 and image.data == artwork('nature-2')
    assert image.mimetype == 'image/webp' and image.headers['Cache-Control'] == 'private, no-store'
    assert viewer.client.get(address.replace(friend.uid, uuid4().hex)).status_code == 403

    custom = artwork('space-6')
    asset = uuid4().hex
    media_store(friend.db.connection, friend.db.root).write(asset, custom)
    with friend.db.connection() as c:
        c.execute('INSERT INTO media VALUES(?,?,?,?,?,?,?,?)',
                  (asset, friend.uid, 'image/webp', len(custom), 256, 256, 1, 0))
    avatar({'avatar_id': asset})
    assert viewer.client.get(address).data == custom
    avatar({})
    assert viewer.client.get(address).status_code == 404
    avatar({'avatar_preset': 'nature-3'})

    with monkeypatch.context() as legacy:
        def unavailable(*args):
            error = FederationError('peer_rejected_404')
            error.status_code = 404
            raise error
        legacy.setattr(viewer.service.transport, 'post', unavailable)
        assert viewer.client.get(address).status_code == 404
    assert viewer.client.get(address).data == artwork('nature-3')
    assert viewer.client.post(PATH, json={'actor': viewer.uid, 'target': friend.uid}).status_code == 403

    with friend.runtime.state.transaction() as c:
        c.execute("UPDATE contacts SET status='blocked' WHERE user_id=?", (friend.uid,))
    assert viewer.client.get(address).status_code == 404
    with viewer.runtime.state.transaction() as c:
        c.execute("UPDATE contacts SET status='blocked' WHERE user_id=?", (viewer.uid,))
    assert viewer.client.get(address).status_code == 403
