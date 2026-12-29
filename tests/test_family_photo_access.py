"""The HTTP, reaction and permission-sync paths must agree on each group."""
import json

import pytest

from app.modules.family_photo_access import has_access, has_grant, send_groups
from app.modules.family_photos import FamilyPhotos


@pytest.mark.parametrize('grant, expected', [
    ({'enabled': False, 'groups': ['-1'], 'write_groups': ['-1']}, None),
    ({'enabled': True, 'groups': ['-1', '-2'], 'write_groups': ['-2', '-3']}, ['-2']),
    ({'enabled': True, 'groups': ['-1']}, []),
    ({'enabled': True, 'groups': '-10', 'write_groups': ['-1']}, []),
    ({'enabled': True, 'groups': ['-1'], 'write_groups': '-10'}, []),
    ({'enabled': True, 'groups': ['*', '-2', None], 'write_groups': ['*', '-2', '-2']}, ['-2']),
    (None, None),
])
def test_write_grant_matches_media_and_reactions(grant, expected):
    settings = {'modules': {'family_photos': True, 'chat': True}, 'family_photo_access': grant}
    session = {'role': 'user', 'settings': json.dumps(settings)}
    assert send_groups(settings, 'user') == expected
    for gid in ('-1', '-2', '-3', '*', None):
        allowed = gid in (expected or [])
        assert FamilyPhotos.write_allowed(session, gid) is allowed
        assert has_access(settings, 'user', gid, write=True) is allowed


def test_discovery_and_background_reads_do_not_enable_chat_or_writes():
    settings = {'modules': {'family_photos': True, 'chat': False},
                'family_photo_access': {'enabled': True, 'groups': ['-1']}}
    assert has_grant(settings, 'user')
    assert has_access(settings, 'user', '-1', require_module=False)
    assert not has_access(settings, 'user', '-1')
    assert not has_access(settings, 'owner', '-1')
    settings['modules']['chat'] = True
    assert has_access(settings, 'user', '-1')
    assert not has_access(settings, 'user', '-1', write=True)
    assert send_groups(settings, 'owner') == ['*']
    assert has_access(settings, 'owner', '-1', write=True)
    assert not has_grant(settings, 'owner', '*', write=True)
    assert not has_grant(settings, 'owner', None, write=True)
    assert not has_access(settings, 'owner', '*')
    assert not has_access(settings, 'owner', None, require_module=False)
