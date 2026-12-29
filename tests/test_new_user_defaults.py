"""Member defaults are a creation-time snapshot, never a read-time migration."""
import json

import pytest

from tests.test_security import client, m, owner, reset
from tests.test_admin import backup, headers
from tests.test_people_groups import workspace
from app.modules import preferences
from app.modules.widget_models import DashboardLayout, default_dashboard, validate_layout


def test_starter_layout_is_portable_and_cannot_share_mutable_settings():
    admin, _, _ = owner()
    uid = admin.get('/api/me').json()['id']
    first = preferences.new_user_settings()
    second = preferences.new_user_settings()
    assert first['modules'] == {
        'files': True, 'tasks': True, 'chat': True, 'notes': True, 'expenses': True, 'tracker': False,
    }
    layout = DashboardLayout.model_validate(first['dashboard'])
    with m.db() as db:
        validate_layout(layout, db, uid, m.fail)
    assert layout.version == 1
    assert [(w.module_id, w.size) for w in layout.instances] == [
        ('clock', '1x1'), ('files', '1x1'), ('tasks', '2x2'),
        ('favorites', '2x1'), ('calendar', '1x1'), ('notes', '2x1'),
    ]
    for widget in layout.instances:
        assert not widget.title and not widget.hidden
        assert not any(widget.config.get(key) for key in (
            'entry_ids', 'items', 'selected', 'links', 'feeds', 'participants', 'list_id',
            'space_id', 'city', 'city_name', 'label', 'cities',
        ))
        assert widget.config.get('latitude') is None and widget.config.get('longitude') is None
    first['modules'].clear()
    first['dashboard']['instances'][0]['config']['title'] = 'personal'
    assert first != second and second == preferences.new_user_settings()


def stored(login):
    with m.db() as db:
        return json.loads(db.execute('SELECT settings FROM users WHERE login=?', (login,)).fetchone()[0])


def sign_in(account):
    user = client()
    result = user.post('/api/login', json=account)
    assert result.status_code == 200, result.text
    user.headers['x-csrf-token'] = result.json()['csrf']
    return user


@pytest.mark.parametrize('route', ['open', 'invitation', 'workspace', 'managed'])
def test_new_members_receive_the_same_personal_settings(route):
    admin, _, _ = owner()
    assert 'dashboard' not in stored('owner') and 'modules' not in stored('owner')
    account = {'login': 'new-member', 'password': 'Member-password-123'}
    if route == 'managed':
        response = admin.post('/api/admin/users', json={**account, 'display_name': 'New member'})
        assert response.status_code == 200, response.text
        assert stored(account['login'])['profile']['display_name'] == 'New member'
        user = sign_in(account)
    else:
        data = {**account, 'password_hint': 'A personal hint'}
        if route == 'open':
            assert admin.put('/api/admin/registration', json={'enabled': True}).status_code == 200
        else:
            path = '/api/invites' if route == 'invitation' else f'/api/social/spaces/{workspace(admin)}/invite-links'
            data['invite'] = admin.post(path, json={}).json()['url'].split('/')[-1]
        user = client()
        response = user.post('/api/register', json=data)
        assert response.status_code == 200, response.text
        assert stored(account['login'])['_password_hint'] == data['password_hint']
        user.headers['x-csrf-token'] = response.json()['csrf']
        response = user.post('/api/2fa/skip')
        assert response.status_code == 200, response.text
        user.headers['x-csrf-token'] = response.json()['csrf']

    seed = preferences.new_user_settings()
    current = stored(account['login'])
    assert set(seed) == {'modules', 'dashboard'}
    assert current['modules'] == seed['modules']
    assert current['dashboard'] == seed['dashboard']
    assert user.get('/api/me').json()['role'] == 'member'
    assert user.get('/api/dashboard/layout').json() == seed['dashboard']
    enabled = user.get('/api/modules').json()['enabled']
    assert all(enabled[k] == v for k, v in seed['modules'].items())

    changed = user.put('/api/dashboard/layout', json={'version': 1, 'instances': []})
    assert changed.status_code == 200, changed.text
    assert user.put('/api/modules', json={'enabled': {'tracker': not enabled['tracker']}}).status_code == 200
    again = sign_in(account)
    assert again.get('/api/dashboard/layout').json() == changed.json()
    assert again.get('/api/modules').json()['enabled']['tracker'] != enabled['tracker']
    assert preferences.new_user_settings() == seed


def test_restore_keeps_existing_explicit_and_unset_member_preferences(monkeypatch):
    admin, _, _ = owner()
    old = {'login': 'legacy', 'password': 'Member-password-123'}
    custom = {**old, 'login': 'custom'}
    with monkeypatch.context() as previous_release:
        previous_release.setattr(preferences, 'new_user_settings', lambda: {})
        for account in (old, custom):
            assert admin.post('/api/admin/users', json=account).status_code == 200
    user = sign_in(custom)
    assert user.put('/api/modules', json={'enabled': {'notes': False}}).status_code == 200
    changed = user.put('/api/dashboard/layout', json={'version': 1, 'instances': []})
    assert changed.status_code == 200
    snapshot = backup(admin)
    response = admin.post('/api/admin/backups/restore', content=snapshot, headers=headers())
    assert response.status_code == 200, response.text
    legacy = sign_in(old)
    assert legacy.get('/api/dashboard/layout').json() == default_dashboard()
    assert 'dashboard' not in stored('legacy') and 'modules' not in stored('legacy')
    assert legacy.get('/api/modules').json()['enabled']['notes']
    again = sign_in(custom)
    assert not again.get('/api/modules').json()['enabled']['notes']
    assert again.get('/api/dashboard/layout').json() == changed.json()
