"""Exercise psycopg_pool's real waiting queue and background retry worker."""
from threading import Event
from unittest.mock import MagicMock, Mock

import psycopg
import pytest
from psycopg.pq import TransactionStatus
from psycopg_pool import PoolTimeout, TooManyRequests

from app.data_crypto import DataCipher
from app.database import Database, DatabaseUnavailable


@pytest.fixture
def database(tmp_path, monkeypatch):
    offline = Event()
    connections = []

    def connect(*args, **kwargs):
        if offline.is_set():
            raise psycopg.OperationalError("test database is offline")
        raw = MagicMock()
        raw.pgconn.transaction_status = TransactionStatus.IDLE
        connections.append(raw)
        return raw

    monkeypatch.setattr(psycopg.Connection, "connect", staticmethod(connect))
    backend = Database(tmp_path, url="postgresql://unused/test", cipher=DataCipher.ephemeral())
    backend.start_pool()
    try:
        yield backend, offline, connections
    finally:
        backend.close_pool()


def test_depleted_pool_recovers_after_waiting_queue_fills(database, monkeypatch):
    backend, offline, connections = database
    pool = backend._pool
    exhausted = Event()
    reconnect_failed = pool.reconnect_failed

    def observe_failure():
        reconnect_failed()
        exhausted.set()

    monkeypatch.setattr(pool, "reconnect_failed", observe_failure)
    # A single waiter and a short retry window reach the same failure
    # state as a busy server without holding up the suite for minutes.
    pool.resize(1, 1)
    pool.max_waiting = 1
    pool.reconnect_timeout = 0.2
    raw = pool.getconn()
    offline.set()
    raw.pgconn.transaction_status = TransactionStatus.UNKNOWN
    pool.putconn(raw)
    with pytest.raises(PoolTimeout):
        pool.getconn(timeout=0.02)
    with pytest.raises(TooManyRequests):
        pool.getconn(timeout=0.02)
    assert exhausted.wait(timeout=3)

    offline.clear()
    # wait() observes the background refill without requesting a new
    # connection. An expired waiter cannot start that refill itself.
    pool.wait(timeout=3)
    backend.check_readiness()
    assert pool.get_stats()["requests_waiting"] == 0
    assert len(connections) == 2
    connections[-1].execute.assert_any_call("SELECT 1 FROM app_settings LIMIT 1")


def test_failure_callback_leaves_active_and_closed_pools_alone(database, monkeypatch):
    backend, _, _ = database
    pool = backend._pool
    check = Mock()
    monkeypatch.setattr(pool, "check", check)
    with pool.connection():
        assert pool.get_stats()["pool_available"] == 0
        pool.reconnect_failed()
    backend.close_pool()
    pool.reconnect_failed()
    check.assert_not_called()


def test_interrupted_commit_is_never_replayed(database):
    backend, _, connections = database
    raw = connections[0]
    raw.broken = True
    raw.commit.side_effect = psycopg.errors.AdminShutdown("interrupted")
    raw.commit.reset_mock()
    with pytest.raises(DatabaseUnavailable):
        with backend.connection():
            pass
    raw.commit.assert_called_once_with()
    raw.rollback.assert_called_once_with()


def test_operational_error_on_healthy_connection_is_not_an_outage(database):
    backend, _, connections = database
    connections[0].broken = False
    with pytest.raises(psycopg.errors.QueryCanceled):
        with backend.connection():
            raise psycopg.errors.QueryCanceled("cancelled")
