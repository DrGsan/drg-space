"""Lossless subset of private documents eligible for a browser copy."""
import json
import re
import secrets

from app.http import HTTPError
from app.i18n import message
from app.note_access import PREFIX as ACCESS

# This predicate is shared by sync, receipt lookup and the locked write path.
# Root-only pages have no ancestor rules to resolve. Even an inactive local
# access rule or a retained CRDT is grounds to leave that page online.
ELIGIBLE = """
 SELECT n.id,n.title,n.body,n.blocks,n.version,n.updated FROM notes n
 WHERE n.user_id=? AND n.parent_id IS NULL AND n.space_id IS NULL
 AND n.deleted IS NULL AND n.locked=0
 AND n.id NOT IN (SELECT parent_id FROM notes WHERE parent_id IS NOT NULL AND deleted IS NULL)
 AND NOT EXISTS (SELECT 1 FROM app_settings WHERE key=?||n.id)
 AND NOT EXISTS (SELECT 1 FROM note_permissions WHERE note_id=n.id)
 AND n.id NOT IN (SELECT note_id FROM shares WHERE revoked=0)
 AND NOT EXISTS (SELECT 1 FROM federation_grants WHERE note_id=n.id AND active=1)
 AND NOT EXISTS (SELECT 1 FROM collaborative_docs WHERE note_id=n.id)
 AND NOT EXISTS (SELECT 1 FROM note_databases WHERE note_id=n.id)
 AND NOT EXISTS (SELECT 1 FROM database_records WHERE note_id=n.id)
 AND NOT EXISTS (SELECT 1 FROM notion_pages WHERE note_id=n.id)
 AND n.id NOT IN (SELECT note_id FROM notion_roots WHERE note_id IS NOT NULL)
 AND NOT EXISTS (SELECT 1 FROM note_assets WHERE note_id=n.id)
 AND NOT EXISTS (SELECT 1 FROM note_comments WHERE note_id=n.id)
 AND NOT EXISTS (SELECT 1 FROM files WHERE id=n.id)
 AND NOT EXISTS (SELECT 1 FROM files WHERE parent_id=n.id AND user_id=n.user_id)
"""
DEFAULTS = {'backgroundColor': 'default', 'textColor': 'default', 'textAlignment': 'left',
            'linkDisplay': 'auto', 'title': '', 'description': '', 'url': ''}
OBJECT = re.compile(r'/(?:api|page|files|share|shared)/|\]\(|<\s*(?:img|video|audio|iframe)\b', re.I)
MARKDOWN = re.compile(r'^(?: {0,3}(?:[#>]|[-*+]\s|\d+\.\s|```|~~~|:::)|\t)|\*\*|__|~~|`', re.M)


def _paragraph(block):
    if (not isinstance(block, dict) or block.get('type') != 'paragraph'
            or set(block) - {'id', 'type', 'props', 'content', 'children'}
            or block.get('children', []) != []):
        return None
    props = block.get('props', {})
    if not isinstance(props, dict) or any(k not in DEFAULTS or v != DEFAULTS[k] for k, v in props.items()):
        return None
    content = block.get('content', [])
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return None
    parts = []
    for span in content:
        if (not isinstance(span, dict) or set(span) - {'type', 'text', 'styles'}
                or span.get('type') != 'text' or span.get('styles', {}) != {}
                or not isinstance(span.get('text'), str)):
            return None
        parts.append(span['text'])
    return ''.join(parts)


def _plain(note):
    if note['blocks'] is None:
        return None if MARKDOWN.search(note['body']) else note['body']
    blocks = json.loads(note['blocks'])
    if not isinstance(blocks, list):
        return None
    lines = [_paragraph(block) for block in blocks]
    if None in lines or any('\n\n' in line for line in lines):
        return None
    body = '\n\n'.join(lines)
    # The browser trims a trailing empty paragraph from its Markdown projection.
    # Do not silently flatten a different or richer source representation.
    if (lines and body.split('\n\n') != lines) or note['body'] not in (body, body.rstrip(), ''):
        return None
    return body


def _snapshot(note):
    body = _plain(note)
    if body is None or len(body) > 200000 or OBJECT.search(body):
        return None
    return {k: note[k] for k in ('id', 'title', 'version', 'updated')} | {'body': body}


def available(c, uid, nid):
    note = c.execute(ELIGIBLE + ' AND n.id=?', (uid, ACCESS, nid)).fetchone()
    if not note or _snapshot(note) is None:
        raise HTTPError(404, message('pageNotFound'))
    return note


def snapshots(c, uid, data):
    checked, revoked, notes, cursor = [], [], [], None
    if data.known:
        marks = ','.join('?' for _ in data.known)
        rows = c.execute(ELIGIBLE + f' AND n.id IN ({marks})', (uid, ACCESS, *data.known))
        checked = [item for row in rows if (item := _snapshot(row)) is not None]
        allowed = {item['id'] for item in checked}
        revoked = [nid for nid in data.known if nid not in allowed]
    if not data.check_only:
        # Page by inspected candidates, including unsupported blocks. A cursor
        # can therefore be present even if none of this batch was suitable.
        query, args = ELIGIBLE, [uid, ACCESS]
        if data.cursor:
            updated, nid = data.cursor.split(':')
            query += ' AND (n.updated<? OR (n.updated=? AND n.id>?))'
            args.extend((int(updated), int(updated), nid))
        rows = c.execute(query + ' ORDER BY n.updated DESC,n.id LIMIT 11', args).fetchall()
        if len(rows) > 10:
            cursor = f"{rows[9]['updated']}:{rows[9]['id']}"
        notes = [item for row in rows[:10] if (item := _snapshot(row)) is not None]
    return dict(checked=checked, revoked=revoked, notes=notes, cursor=cursor)


def content(note, text):
    """Preserve existing block IDs and never turn a rich page into raw Markdown."""
    if OBJECT.search(text):
        raise HTTPError(422, message('invalidPageContent'))
    if note is not None and note['blocks'] is None:
        if MARKDOWN.search(text):
            raise HTTPError(422, message('invalidPageContent'))
        return text, None
    old = json.loads(note['blocks']) if note is not None else []
    if note is not None and _plain(note) == text:
        return note['body'], old
    if text.count('\n\n') >= 2000:
        raise HTTPError(422, message('pageIsTooLarge'))
    blocks = []
    for i, line in enumerate(text.split('\n\n')):
        block = old[i] if i < len(old) else {'id': secrets.token_urlsafe(12), 'type': 'paragraph'}
        if _paragraph(block) != line:
            if isinstance(block.get('content'), str):
                block['content'] = line
            else:
                block['content'] = [{'type': 'text', 'text': line, 'styles': {}}] if line else []
        blocks.append(block)
    return text, blocks
