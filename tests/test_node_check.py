from unittest.mock import Mock

from scripts import node_check as node


def test_repair_only_when_missing(tmp_path, monkeypatch):
    state = tmp_path / "state"
    state.mkdir()
    launch = Mock()
    launch.return_value.poll.return_value = None
    monkeypatch.setattr(node, "launch", launch)
    monkeypatch.setattr(node.time, "sleep", lambda _: None)
    monkeypatch.setattr(node, "running", lambda *_: False)
    assert node.inspect(tmp_path, True, None)["api"] == "missing_accounts"
    (state / "accounts.sqlite").write_bytes(b"fixture")
    monkeypatch.setattr(node, "healthy", lambda _: False)
    assert node.inspect(tmp_path, False, None)["api"] == "unavailable"
    launch.assert_not_called()
    monkeypatch.setattr(node, "healthy", Mock(side_effect=[False, True, True]))
    monkeypatch.setattr(node, "check", lambda _: None)
    assert node.inspect(tmp_path, True, "example.org") == {"api": "ok", "https": "ok"}
    assert [c.args[1] for c in launch.call_args_list] == ["api", "tunnel"]


def test_bad_https_does_not_replace_live_tunnel(tmp_path, monkeypatch):
    (tmp_path / "state").mkdir()
    (tmp_path / "state/accounts.sqlite").write_bytes(b"fixture")
    monkeypatch.setattr(node, "running", lambda *_: True)
    monkeypatch.setattr(node, "healthy", lambda _: True)
    monkeypatch.setattr(node, "check", Mock(side_effect=TimeoutError))
    launch = Mock()
    monkeypatch.setattr(node, "launch", launch)
    assert node.inspect(tmp_path, True, "example.org")["https"] == "unavailable"
    launch.assert_not_called()
