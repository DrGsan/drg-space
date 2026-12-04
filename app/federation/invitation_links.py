"""One-hour introductions. Public HTTPS exchanges cards, never resource access."""
import hashlib
import json
import re
import secrets
import time
from urllib.parse import urlencode

import httpx
from flask import request

from app.http import Request
from .actors import canonical
from .identity import FederationError, normalize_origin
from .protocol import MAX_BODY_BYTES

EXCHANGE_PATH = '/_drg/federation/v1/link'
LOCAL_PATH = '/api/federation/invitation-links'
LIFETIME = 3600
PREFIX = 'friend-link:'


def origin(value):
    try:
        return normalize_origin(value)
    except ValueError:
        raise FederationError('link_invalid_origin') from None


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def token_id(token):
    if not isinstance(token, str) or not re.fullmatch(r'[A-Za-z0-9_-]{43}', token):
        raise FederationError('link_unavailable')
    return hashlib.sha256(token.encode()).hexdigest()


def confirmation(offer):
    value = digest(['drg-friend-link-v1', offer['id'], offer['issuer'], offer['claim']])
    return f'{int(value[:12], 16) % 100_000_000:08d}'


def get(connection, identity):
    row = connection.execute('SELECT subject,expires FROM challenges WHERE id=?', (identity,)).fetchone()
    if not row or row['expires'] <= int(time.time()) or not row['subject'].startswith(PREFIX):
        raise FederationError('link_unavailable')
    return json.loads(row['subject'].split(':', 2)[2])


def put(connection, offer):
    subject = PREFIX + offer['owner'] + ':' + canonical(offer).decode()
    connection.execute('INSERT INTO challenges(id,subject,expires) VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET subject=excluded.subject',
                       (offer['id'], subject, offer['expires']))


def summary(offer):
    result = {key: offer[key] for key in ('id', 'expires', 'recipient', 'status')}
    if offer['claim']:
        result.update(friend=offer['claim']['profile'], server=offer['claim']['server']['origin'])
    return result


def exchange(transport, issuer, body):
    """Fixed endpoint, normal PKI, public addresses pinned across DNS/TLS."""
    endpoint, addresses = transport.addresses(issuer)
    destination = httpx.URL(issuer + EXCHANGE_PATH).copy_with(host=addresses[0])
    try:
        with httpx.Client(verify=transport.context, timeout=5, follow_redirects=False, trust_env=False) as client:
            with client.stream('POST', destination, json=body, headers={'Host': endpoint.netloc},
                               extensions={'sni_hostname': endpoint.hostname}) as response:
                if 400 <= response.status_code < 500:
                    raise FederationError('link_unavailable')
                if response.status_code != 200:
                    raise FederationError('peer_unavailable')
                received = bytearray()
                for chunk in response.iter_bytes(4096):
                    received.extend(chunk)
                    if len(received) > MAX_BODY_BYTES:
                        raise FederationError('link_unavailable')
            result = json.loads(received)
            if not isinstance(result, dict):
                raise FederationError('link_unavailable')
            return result
    except FederationError:
        raise
    except (httpx.HTTPError, ValueError):
        raise FederationError('peer_unavailable') from None


def matched(offer, uid, intent, received):
    other = offer['claim']['actor']
    if (offer['status'] != 'approved' or offer['owner'] != uid or
            intent.target_actor_id != uid or
            (other['server_id'], other['actor_id'], other['device_id']) !=
            (intent.actor_server_id, intent.actor_id, intent.device_id)):
        raise FederationError('link_unavailable')
    if received['status'] not in ('confirmed', 'accepted'):
        raise FederationError('invitation_state')


def accept(connection, contact, intent, peer_id):
    offer = get(connection, intent.payload['link_id'])
    matched(offer, intent.target_actor_id, intent, contact)
    if contact['status'] != 'accepted':
        connection.execute("UPDATE contacts SET status='accepted',invitation=? WHERE user_id=? AND peer_id=? AND actor_id=?",
                           (intent.event_id, intent.target_actor_id, peer_id, intent.actor_id))
    offer['status'] = 'completed'
    put(connection, offer)
    return {'status': 'accepted'}


def install(service, package_for, parse_package, store_contact, protect_peer):
    router = service.router

    @router.post(LOCAL_PATH)
    def create_link():
        uid = service.local_user()
        body, _ = service.body()
        service.fields(body, ('recipient', 'device_id'))
        recipient = origin(body['recipient'])
        issuer = origin(service.m.PUBLIC_URL)
        if recipient == issuer:
            raise FederationError('link_invalid_origin')
        token = secrets.token_urlsafe(32)
        stamp = int(time.time())
        with service.state.transaction() as connection:
            service.guard(connection)
            connection.execute('DELETE FROM challenges WHERE expires<=? AND subject LIKE ?', (stamp, PREFIX+'%'))
            count = connection.execute('SELECT COUNT(*) FROM challenges WHERE subject LIKE ?', (PREFIX + uid + ':%',)).fetchone()[0]
            if count >= 12:
                raise FederationError('link_capacity')
            public = package_for(connection, uid, body['device_id'])
            offer = dict(id=token_id(token), owner=uid, recipient=recipient, issuer=public,
                         claim=None, expires=stamp+LIFETIME, status='pending')
            put(connection, offer)
        return summary(offer) | {'url': recipient + '/#' + urlencode({'friend-link':token, 'issuer':issuer})}

    @router.get(LOCAL_PATH)
    def list_links():
        uid = service.local_user()
        with service.state.transaction() as connection:
            service.guard(connection)
            rows = connection.execute('SELECT subject FROM challenges WHERE subject LIKE ? AND expires>? ORDER BY expires DESC',
                                      (PREFIX + uid + ':%', int(time.time())))
            return {'links': [summary(json.loads(row[0].split(':', 2)[2])) for row in rows]}

    @router.post(LOCAL_PATH + '/<link_id>/cancel')
    def cancel_link(link_id):
        uid = service.local_user()
        with service.state.transaction() as connection:
            service.guard(connection)
            offer = get(connection, link_id)
            if offer['owner'] != uid or offer['status'] not in ('pending','claimed'):
                raise FederationError('link_unavailable')
            offer['status'] = 'cancelled'
            put(connection, offer)
        return {'cancelled': True}

    @router.post(LOCAL_PATH + '/<link_id>/approve')
    def approve_link(link_id):
        uid = service.local_user()
        body, _ = service.body()
        service.fields(body, ('code',))
        with service.state.transaction() as connection:
            service.guard(connection)
            offer = get(connection, link_id)
            if (offer['owner'] != uid or offer['status'] != 'claimed' or
                    not isinstance(body['code'], str) or not re.fullmatch(r'[0-9]{8}', body['code']) or
                    not secrets.compare_digest(body['code'], confirmation(offer))):
                raise FederationError('link_confirmation_required')
            package = parse_package(offer['claim'])
        can_add_peer = protect_peer(package[0].server_id)
        with service.state.transaction() as connection:
            service.guard(connection)
            current = get(connection, link_id)
            if current != offer:
                raise FederationError('link_unavailable')
            store_contact(connection, uid, package, owner=can_add_peer)
            offer['status'] = 'approved'
            put(connection, offer)
        if service.on_enable:
            service.on_enable()
        return summary(offer) | {'package':offer['claim']}

    @router.post(LOCAL_PATH + '/resolve')
    def resolve_link():
        uid = service.local_user()
        body, _ = service.body()
        service.fields(body, ('issuer','token','action','device_id'))
        issuer = origin(body['issuer'])
        token_id(body['token'])
        recipient = origin(service.m.PUBLIC_URL)
        action = body['action']
        if issuer == recipient or action not in ('inspect','claim','receipt'):
            raise FederationError('link_unavailable')
        with service.state.transaction() as connection:
            service.guard(connection)
            package = package_for(connection, uid, body['device_id'])
        result = exchange(service.transport, issuer, {'recipient':recipient,'token':body['token'],
                                                       'action':action,'package':package if action != 'inspect' else None})
        parse_package(result.get('issuer'))
        if action != 'inspect':
            expected = confirmation({'id':token_id(body['token']), 'issuer':result['issuer'], 'claim':package})
            if result.get('code') != expected:
                raise FederationError('link_confirmation_required')
        return result

    @router.post(EXCHANGE_PATH)
    def public_link():
        service.m.protection.rate(Request(request), 'federation-link-exchange', 80)
        body, _ = service.body()
        service.fields(body, ('recipient','token','action','package'))
        identity = token_id(body['token'])
        with service.state.transaction() as connection:
            service.guard(connection)
            offer = get(connection, identity)
            if (offer['recipient'] != body['recipient'] or offer['status'] == 'cancelled' or
                    offer['status'] == 'completed' and body['action'] != 'receipt'):
                raise FederationError('link_unavailable')
            with service.application(connection) as database:
                from app.account_lifecycle import pending
                if pending(database, offer['owner']):
                    raise FederationError('link_unavailable')
            result = {'issuer':offer['issuer'], 'expires':offer['expires']}
            if body['action'] == 'inspect':
                return result
            parse_package(body['package'])
            if offer['status'] == 'pending' and body['action'] == 'claim':
                offer['claim'] = body['package']
                offer['status'] = 'claimed'
                put(connection, offer)
            if body['action'] not in ('claim','receipt') or offer['claim'] != body['package']:
                raise FederationError('link_unavailable')
            return result | {'code':confirmation(offer),'approved':offer['status'] in ('approved','completed')}
