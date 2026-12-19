from threading import Event
from unittest.mock import Mock

from scripts import node_guard as guard


def test_only_restart_after_consecutive_failures(monkeypatch):
    probe = Mock(side_effect=[False, False, True, False, False, False])
    monkeypatch.setattr(guard, "healthy", probe)
    child = Mock()
    child.poll.return_value = None
    assert guard.monitor(child, 8877, Event(), 0) == "unhealthy"
    assert probe.call_count == 6
    child.poll.return_value = 1
    assert guard.monitor(child, 8877, Event(), 0) == "exited"
    stopped = Event()
    stopped.set()
    assert guard.monitor(child, 8877, stopped, 0) == "stopped"


def test_probe_requires_private_boundary(monkeypatch):
    conn = Mock()
    monkeypatch.setattr(guard.http.client, "HTTPConnection", lambda *a, **kw: conn)
    response = conn.getresponse.return_value
    response.status = 401
    response.read.return_value = b'{"error":"unauthorized"}'
    response.getheader.return_value = "no-store"
    assert guard.healthy(8877)
    response.status = 200
    assert not guard.healthy(8877)
    conn.request.side_effect = TimeoutError
    assert not guard.healthy(8877)
    assert conn.close.call_count == 3
