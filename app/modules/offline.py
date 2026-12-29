"""Authenticated, owner-only browser note sync. No queue of raw HTTP requests."""
import json
from contextlib import contextmanager
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app import offline_devices as devices, offline_pages as pages
from app.http import JSONResponse, Request
from app.i18n import message
from app.modules.preferences import module_enabled

PageID = Annotated[str, Field(pattern=r'^[A-Za-z0-9_-]{1,100}$')]
Identifier = Annotated[str, Field(pattern=r'^[a-f0-9]{32}$')]
OperationID = Annotated[str, Field(pattern=r'^[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$')]


class Device(BaseModel):
    account_id: Identifier
    installation: Identifier
    generation: Identifier
    device_id: str = Field(pattern=r'^[a-f0-9]{64}$')


class Bound(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    device: Device


class Sync(Bound):
    cursor: str | None = Field(default=None, pattern=r'^[0-9]{1,12}:[A-Za-z0-9_-]{1,100}$')
    known: list[PageID] = Field(default_factory=list, max_length=50)
    check_only: bool = False


class Receipt(Bound):
    operation_id: OperationID


class Edit(Receipt):
    note_id: PageID | None
    version: int | None = Field(ge=1, le=2**53-1)
    title: str = Field(min_length=1, max_length=200)
    body: str = Field(max_length=200000)

    @model_validator(mode='after')
    def validate_edit(self):
        if (self.note_id is None) != (self.version is None):
            raise ValueError(message('invalidPage'))
        if not self.title.strip() or '\x00' in self.title or '\x00' in self.body:
            raise ValueError(message('invalidPageContent'))
        return self


def register_offline(router, db, ready, now, fail, rate, insert_page, update_page):
    from app.modules.notes import PageInput, validate_blocks

    @contextmanager
    def transaction(request, action, device=None):
        session = ready(request)
        uid = session['user_id']
        if rate and action in ('register', 'apply'):
            rate(request, 'offline-' + action, 12 if action == 'register' else 240, 60, subject=uid)
        with db() as c:
            if action in ('sync', 'receipt'):
                # Keep the registration, current eligibility and selected
                # documents on a single snapshot, without blocking writers.
                if c.backend.kind == 'postgres':
                    c.raw.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
                else:
                    c.raw.execute('BEGIN')
            else:
                # The shared SQLite writer / PostgreSQL transaction lock
                # serializes retries with writes, sharing, logout and revoke.
                c.execute('BEGIN IMMEDIATE')
            stamp = now()
            current = c.execute("SELECT u.settings FROM sessions s JOIN users u ON u.id=s.user_id "
                                "WHERE s.token=? AND s.user_id=? AND s.expires>? AND s.stage='full'",
                                (session['token'], uid, stamp)).fetchone()
            if not current:
                fail(401, message('sessionHasBeenRevokedOrExpired'))
            if not module_enabled(json.loads(current['settings']), 'notes'):
                fail(403, message('invalidSession'))
            if device is None:
                info = (devices.register if action == 'register' else devices.identity)(c, uid, stamp)
            else:
                info = devices.authorize(c, uid, stamp, device, action)
            yield c, session, info

    @router.post('/api/offline/identity')
    def identity(request: Request):
        with transaction(request, 'identity') as (_, _, info):
            return info

    @router.post('/api/offline/register')
    def register(request: Request):
        with transaction(request, 'register') as (_, _, info):
            return info

    @router.post('/api/offline/renew')
    def renew(request: Request, data: Bound):
        with transaction(request, 'renew', data.device) as (_, _, info):
            return info

    @router.post('/api/offline/revoke')
    def revoke(request: Request, data: Bound):
        with transaction(request, 'revoke', data.device) as (_, _, info):
            return info

    @router.post('/api/offline/sync')
    def sync(request: Request, data: Sync):
        with transaction(request, 'sync', data.device) as (c, session, info):
            result = pages.snapshots(c, session['user_id'], data)
            devices.creation_ids(c, info, result['notes'] + result['checked'])
            return info | result

    def lookup(c, info, op):
        saved = devices.receipt(c, info, op)
        if saved:
            # A previous success is not a permanent capability to inspect it.
            pages.available(c, info['account_id'], saved['result']['note_id'])
        return saved

    @router.post('/api/offline/receipt')
    def receipt(request: Request, data: Receipt):
        with transaction(request, 'receipt', data.device) as (c, _, info):
            saved = lookup(c, info, data.operation_id)
            return {'receipt': saved['result'] if saved else None}

    @router.post('/api/offline/apply')
    def apply(request: Request, data: Edit):
        with transaction(request, 'apply', data.device) as (c, session, info):
            saved = lookup(c, info, data.operation_id)
            if saved:
                if saved['hash'] != devices.fingerprint(data):
                    return JSONResponse({'detail': message('invalidPageContent'), 'code': 'offlineOperationMismatch'}, 409)
                return saved['result']
            uid = session['user_id']
            note = pages.available(c, uid, data.note_id) if data.note_id else None
            if note and note['version'] != data.version:
                fail(409, message('thePageHasBeenChangedInADifferent'))
            body, blocks = pages.content(note, data.body)
            validate_blocks(blocks, fail)
            edit = PageInput(title=data.title, body=body, blocks=blocks, version=data.version)
            if note:
                update_page(c, data.note_id, edit, session)
                nid = data.note_id
            else:
                nid = insert_page(c, edit, session)
            written = pages.available(c, uid, nid)
            return devices.remember(c, info, data, written)
