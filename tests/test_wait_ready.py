"""Test the installation probe without a server or real delays."""
from pathlib import Path
import runpy
from unittest.mock import Mock, call

import pytest


@pytest.fixture
def probe(monkeypatch):
    wait = runpy.run_path(str(Path(__file__).parents[1] / 'scripts/wait-ready.py'))['wait_ready']
    clock = Mock()
    clock.monotonic.return_value = 0

    def advance(seconds):
        clock.monotonic.return_value += seconds

    clock.sleep.side_effect = advance
    connection = Mock()
    monkeypatch.setitem(wait.__globals__, 'time', clock)
    monkeypatch.setitem(wait.__globals__, 'HTTPConnection', connection)
    return wait, connection.return_value, clock


def test_retries_transient_failures_and_checks_readiness(probe):
    wait, conn, clock = probe
    ready = Mock(status=200)
    ready.read.return_value = b'{"ok":true}'
    conn.getresponse.side_effect = [ConnectionRefusedError(), Mock(status=503), ready]
    wait()
    assert conn.request.call_args_list == [call('GET', '/api/ready')] * 3
    assert conn.close.call_count == 3
    assert clock.monotonic() == 4


def test_repeated_outage_ends_with_failure(probe):
    wait, conn, clock = probe
    conn.getresponse.return_value.status = 503
    with pytest.raises(SystemExit, match='within 5s.*503'):
        wait(5)
    assert clock.monotonic() == 5
    assert conn.close.call_count == 3


@pytest.mark.parametrize('status,body', [(302, b''), (401, b''), (200, b'<html>'), (200, b'{"ok":false}')])
def test_unexpected_responses_never_signal_success(probe, status, body):
    wait, conn, clock = probe
    conn.getresponse.return_value.status = status
    conn.getresponse.return_value.read.return_value = body
    with pytest.raises(SystemExit, match='readiness'):
        wait()
    assert clock.monotonic() == 0
    assert conn.close.call_count == 1
