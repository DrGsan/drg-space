import json

import pytest

from app import workspace_management
from app.app_settings import read_json
from tests.test_security import m, reset


def test_read_json_uses_exact_key_and_current_transaction():
    key = 'example:one_%'
    with m.db() as db:
        db.execute('INSERT INTO app_settings(key,value) VALUES(?,?)', ('example:one-2', 'true'))
        assert read_json(db, key) is None

        value = {'items': ['one', 'two'], 'count': 2}
        db.execute('INSERT INTO app_settings(key,value) VALUES(?,?)', (key, json.dumps(value)))
        assert read_json(db, key) == value
        db.execute('UPDATE app_settings SET value=? WHERE key=?', ('false', key))
        assert read_json(db, key) is False
        db.execute('DELETE FROM app_settings WHERE key=?', (key,))
        assert read_json(db, key) is None


def test_read_json_propagates_malformed_value():
    with m.db() as db:
        db.execute('INSERT INTO app_settings(key,value) VALUES(?,?)', ('example:broken', '{'))
        with pytest.raises(json.JSONDecodeError):
            read_json(db, 'example:broken')


def test_read_preserves_the_access_cache_and_workspace_write_invalidates_it():
    key = 'example:workspace'
    with m.db() as db:
        cache = db.note_access_index = object()
        assert read_json(db, key) is None
        assert db.note_access_index is cache and not db.realtime_dirty
        workspace_management.write(db, key, {'version': 1})
        assert db.note_access_index is None and db.realtime_dirty
        assert read_json(db, key) == {'version': 1}


def test_cleanup_preserves_legacy_receipts_and_unexpired_list_notices():
    from app.federation import directory, reminders, task_list_notices, task_lists
    from app.retention import purge_service_records

    stamp = m.now()
    receipt = reminders.PREFIX + 'user:in:accepted'
    pending = reminders.PREFIX + 'user:in:pending'
    request = directory.request_key('user', 'in', 'expired')
    notice = task_list_notices.inbox_key('user', 'server', 'actor', 'active')
    with m.db() as db:
        accepted = {'status': 'accepted', 'expires': stamp + 1}
        active = {'status': 'pending', 'expires': stamp + 2}
        for key, value in ((receipt, accepted), (pending, active), (notice, active)):
            task_lists.store(db, key, value)
        directory.write(db, request, {'status': 'pending', 'expires': stamp})

        reminders.clear_pending(db)
        purge_service_records(db, stamp)
        assert read_json(db, pending) is None
        assert read_json(db, request) is None
        assert read_json(db, receipt) == accepted
        assert read_json(db, notice) == active

        purge_service_records(db, stamp + 1)
        assert read_json(db, receipt) is None
        assert read_json(db, notice) == active
