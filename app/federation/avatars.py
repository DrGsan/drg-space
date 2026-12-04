"""Transfer only the current profile thumbnail between accepted contacts."""
import base64
import json
import re
import time

from flask import Response, request

from app.account_lifecycle import pending
from app.avatar_presets import PRESETS, artwork
from app.data_crypto import StorageError, media_store
from app.http import Request

from .identity import FederationError

PATH = '/_drg/federation/v1/contacts/avatar'
LOCAL = '/api/federation/contacts/<peer_id>/<actor_id>/avatar'
MAX_BYTES = 256 * 1024
IDS = re.compile('[0-9a-f]{32}')


def valid_id(value):
    return isinstance(value, str) and IDS.fullmatch(value) is not None


def load_profile(db, store, uid):
    row = db.execute('SELECT settings FROM users WHERE id=?', (uid,)).fetchone()
    if not row or pending(db, uid):
        return None
    profile = json.loads(row[0]).get('profile', {})
    preset = profile.get('avatar_preset')
    if isinstance(preset, str) and preset in PRESETS:
        return artwork(preset)
    asset = db.execute(
        'SELECT id,size,mime FROM media WHERE id=? AND user_id=?', (profile.get('avatar_id'), uid),
    ).fetchone()
    if not asset or asset['mime'] != 'image/webp' or not 1 <= asset['size'] <= MAX_BYTES:
        return None
    try:
        body = store.read(asset['id'])
    except (FileNotFoundError, StorageError):
        return None
    return body if len(body) == asset['size'] else None


def decode_thumbnail(value):
    if not isinstance(value, str) or len(value) > ((MAX_BYTES + 2) // 3) * 4:
        return None
    try:
        body = base64.b64decode(value, validate=True)
    except ValueError:
        return None
    return body if 12 < len(body) <= MAX_BYTES and body[:4] == b'RIFF' and body[8:12] == b'WEBP' else None


def install(service):
    router = service.router
    store = media_store(service.m.db, service.m.DATA)

    @router.get(LOCAL)
    def avatar(peer_id, actor_id):
        uid = service.local_user()
        if not valid_id(peer_id) or not valid_id(actor_id):
            return Response(status=404)
        with service.state.transaction() as connection:
            peer = service.peer(connection, peer_id)
            service.contact(connection, uid, peer_id, actor_id, accepted=True)
        service.m.protection.rate(Request(request), 'federation-avatar', 240, subject=uid)
        try:
            result = service.transport.post(peer, PATH, {'actor': uid, 'target': actor_id}, int(time.time()))
        except FederationError as error:
            if getattr(error, 'status_code', 503) in (403, 404):
                return Response(status=404)
            raise
        image = decode_thumbnail(result.get('body')) if isinstance(result, dict) else None
        if image is None:
            return Response(status=404)
        with service.state.transaction() as connection:
            service.peer(connection, peer_id)
            service.contact(connection, uid, peer_id, actor_id, accepted=True)
        return Response(image, content_type='image/webp',
                        headers={'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff'})

    @router.post(PATH)
    def incoming():
        data, raw = service.body()
        peer, verified = service.incoming(raw)
        service.fields(data, ('actor', 'target'))
        if not valid_id(data['actor']) or not valid_id(data['target']):
            raise FederationError('invalid_fields')
        service.m.protection.rate(Request(request), 'federation-avatar-peer', 600, subject=peer.server_id)
        with service.state.transaction() as connection:
            service.peer(connection, peer.server_id)
            service.contact(connection, data['target'], peer.server_id, data['actor'], accepted=True)
            image = load_profile(connection.application_connection, store, data['target'])
        return service.signed_result(peer, verified, {'body': base64.b64encode(image).decode('ascii') if image else None})
