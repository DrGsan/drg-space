"""Body limits in the optional HTTPS overlay. The tests never start a Compose stack."""
import http.client
import shutil
import socket
import subprocess
import time
from pathlib import Path

import pytest

from app.archive_stream import maximum_upload
from tests.test_init_env import clean_environment, compose_configuration

ROOT = Path(__file__).resolve().parents[1]
MIB = 1024**2


def proxy_environment(tmp_path, overrides):
    config = tmp_path / '.env'
    config.write_text('APP_SECRET=test-only\nSITE_DOMAIN=localhost\n')
    services = compose_configuration(config, tmp_path, overrides, ('compose.production.yaml',))['services']
    env = services['caddy']['environment']
    for key in ('ARCHIVE_MAX_GB', 'MAX_FILE_SIZE_MB'):
        assert env[key] == services['app']['environment'][key]
    # Run Compose's startup calculation without launching a container. Compose
    # escapes dollars when rendering config as reusable Compose input.
    stub = tmp_path / 'caddy'
    stub.write_text('#!/bin/sh\nprintf "%s" "$CADDY_RESTORE_MAX_BYTES"\n')
    stub.chmod(0o700)
    shell = [s.replace('$$', '$') for s in services['caddy']['command']]
    run_env = clean_environment() | env
    run_env['PATH'] = str(tmp_path) + ':' + run_env['PATH']
    env['CADDY_RESTORE_MAX_BYTES'] = subprocess.check_output(shell, env=run_env, text=True, timeout=5)
    return env


@pytest.mark.parametrize('overrides', [{}, {'MAX_FILE_SIZE_MB': '2', 'ARCHIVE_MAX_GB': '1'},
                                       {'MAX_FILE_SIZE_MB': '25600', 'ARCHIVE_MAX_GB': '1024'}])
def test_proxy_matches_application_limits(tmp_path, overrides):
    env = proxy_environment(tmp_path, overrides)
    assert int(env['MAX_FILE_SIZE_MB']) == int(overrides.get('MAX_FILE_SIZE_MB', 10240))
    assert int(env['CADDY_RESTORE_MAX_BYTES']) == maximum_upload(int(overrides.get('ARCHIVE_MAX_GB', 50)) * 1024**3)


def check_length(port, method, path, size):
    # Caddy rejects oversized Content-Length before reading the payload.
    # A local 204 handler lets us probe GiB boundaries without sending GiB.
    conn = http.client.HTTPConnection('127.0.0.1', port, timeout=3)
    try:
        conn.request(method, path, headers={'Content-Length': str(size)})
        return conn.getresponse().status
    finally:
        conn.close()


@pytest.mark.skipif(not shutil.which('caddy'), reason='Requires the Caddy CLI')
@pytest.mark.parametrize('overrides', [{}, {'MAX_FILE_SIZE_MB': '2', 'ARCHIVE_MAX_GB': '1'}])
def test_caddy_applies_only_the_limit_for_the_requested_route(tmp_path, overrides):
    env = clean_environment() | proxy_environment(tmp_path, overrides)
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        port = listener.getsockname()[1]
    env.update(SITE_DOMAIN=f'http://127.0.0.1:{port}', HOME=str(tmp_path))
    upload = int(env['MAX_FILE_SIZE_MB']) * MIB
    restore = int(env['CADDY_RESTORE_MAX_BYTES'])
    if not overrides:
        # Also cover standalone Caddyfile defaults without any Compose variables.
        del env['MAX_FILE_SIZE_MB'], env['CADDY_RESTORE_MAX_BYTES']
    source = (ROOT / 'Caddyfile').read_text()
    config = tmp_path / 'Caddyfile'
    config.write_text('{\n    admin off\n}\n' + source.split('reverse_proxy app:8000 {')[0] + 'respond 204\n}\n')
    proc = subprocess.Popen(['caddy', 'run', '--config', str(config)], cwd=tmp_path, env=env)
    try:
        for _ in range(100):
            assert proc.poll() is None
            try:
                if check_length(port, 'GET', '/', 0) == 204:
                    break
            except ConnectionRefusedError:
                time.sleep(0.05)
        else:
            pytest.fail('Caddy did not start')
        for method, path, limit in [
            ('POST', '/api/files/upload?name=test', upload),
            ('PUT', '/api/files/item/content?version=1', upload),
            ('POST', '/api/shared-files/link/upload?parent_id=root&name=test', upload),
            ('POST', '/api/admin/backups/restore', restore),
            ('POST', '/api/media', 12_000_000),
            ('POST', '/api/federation/chats/server/actor/attachments', 51*MIB),
            ('PUT', '/api/files/upload', 1_000_000),
            ('POST', '/api/files/item/content', 1_000_000),
            ('PUT', '/api/files/item/other/content', 1_000_000),
            ('POST', '/api/files/upload/more', 1_000_000),
            ('PUT', '/api/shared-files/link/upload', 1_000_000),
            ('POST', '/api/shared-files/link/nested/upload', 1_000_000),
            ('POST', '/api/shared-files/link/upload-extra', 1_000_000),
            ('GET', '/api/admin/backups/restore', 1_000_000),
            ('POST', '/api/admin/backups/restore/extra', 1_000_000),
            ('POST', '/api/admin/backups/export', 1_000_000),
            ('POST', '/api/notes', 1_000_000),
        ]:
            for delta in (-1, 0, 1):
                expected = 413 if delta > 0 else 204
                assert check_length(port, method, path, limit + delta) == expected, (method, path, delta)
    finally:
        proc.terminate()
        proc.wait(timeout=5)
