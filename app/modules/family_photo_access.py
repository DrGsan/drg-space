"""Local grants for Media. The archive checks source availability separately."""
import re

GROUP_ID = re.compile(r'(?:-\d{1,20}|export:[a-f0-9]{8,24})')


def _enabled_grant(settings):
    grant = settings.get('family_photo_access')
    return grant if isinstance(grant, dict) and grant.get('enabled') is True else None


def _groups(grant, key):
    groups = grant.get(key)
    return groups if isinstance(groups, list) else ()


def has_grant(settings, role, gid=None, *, write=False):
    """Module discovery can check a grant before the user enables the module."""
    if write and (not isinstance(gid, str) or not GROUP_ID.fullmatch(gid)):
        return False
    if role == 'owner':
        return True
    grant = _enabled_grant(settings)
    if grant is None:
        return False
    if gid is None:
        return True
    return gid in _groups(grant, 'groups') and (not write or gid in _groups(grant, 'write_groups'))


def send_groups(settings, role):
    """Media distinguishes a missing grant from an enabled read-only account."""
    if role == 'owner':
        return ['*']
    grant = _enabled_grant(settings)
    if grant is None:
        return None
    readable = {gid for gid in _groups(grant, 'groups') if isinstance(gid, str) and GROUP_ID.fullmatch(gid)}
    writable = {gid for gid in _groups(grant, 'write_groups') if isinstance(gid, str)}
    return sorted(readable & writable)


def chat_enabled(settings):
    from app.modules.preferences import module_enabled
    return settings.get('modules', {}).get('family_photos') is True and module_enabled(settings, 'chat')


def has_access(settings, role, gid, *, require_module=True, write=False):
    """Require a concrete group even when processing a grant without a live chat."""
    if not isinstance(gid, str) or not GROUP_ID.fullmatch(gid):
        return False
    return has_grant(settings, role, gid, write=write) and (not require_module or chat_enabled(settings))
