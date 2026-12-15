"""Offline backup limits must match the configuration of this installation."""
import base64
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from app import backups
from tests.test_storage_encryption import backup_service, databases, seed


@pytest.mark.parametrize(('process_limit', 'size_gib'), [(None, 7), ('3', 3)])
def test_offline_backup_respects_installation_limit_and_process_override(
        tmp_path, databases, process_limit, size_gib):
    backend = databases()
    seed(backend)
    # Only the recorded size is large. Adding the database must exceed the
    # effective limit before the CLI tries to read the tiny fixture image.
    with backend.connection() as connection:
        connection.execute('UPDATE user_limits SET limit_bytes=NULL')
        connection.execute('UPDATE media SET size=?', (size_gib * 1024**3,))

    root = Path(__file__).resolve().parents[1]
    script = tmp_path / 'scripts' / 'backup.py'
    script.parent.mkdir()
    shutil.copyfile(root / 'scripts' / 'backup.py', script)
    (tmp_path / '.env').write_text('ARCHIVE_MAX_GB=7\n')
    password = tmp_path / 'password'
    password.write_text('Offline-archive-password-123')
    output = tmp_path / 'offline.drgbackup'
    env = {
        'PATH': os.environ['PATH'],
        'PYTHONPATH': str(root),
        'DATA_DIR': str(backend.root),
        'DATABASE_SCHEMA': backend.schema,
        'DATA_ENCRYPTION_KEY': base64.urlsafe_b64encode(backend.cipher.key).decode(),
        'APP_SECRET': 'offline-test-app-secret-at-least-32-characters',
    }
    if process_limit is not None:
        env['ARCHIVE_MAX_GB'] = process_limit
    result = subprocess.run(
        [sys.executable, '-B', str(script), '--offline', '--output', str(output),
         '--password-file', str(password)],
        env=env, cwd=backend.root, capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 1
    assert 'ARCHIVE_MAX_GB' in result.stderr and 'Traceback' not in result.stderr
    assert not output.exists()


def test_database_only_backup_reports_the_configured_limit(databases, monkeypatch):
    service = backup_service(databases())
    monkeypatch.setattr(backups, 'MAX_BACKUP', 1)
    with service.temp() as directory, pytest.raises(backups.BackupError, match='ARCHIVE_MAX_GB'):
        service.snapshot(directory)
