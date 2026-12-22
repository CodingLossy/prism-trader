from prism_trader.mobile_sync import SECTIONS, transfer


def test_session_scoped_delta_removal_and_authorization():
    full = {k: {"v": i} for i, k in enumerate(SECTIONS)}
    full.update(schema="prism.desk.v1", generated="first", paired_paper={"private": 1},
                paired_quotes={"private": 2})
    first = transfer(full, "v1", b"a", b"key")
    assert first["reuse"] == [] and first["data"] == full
    base = first["cursor"]
    for auth, key in ((b"b", b"key"), (b"a", b"new")):
        assert transfer(full, base, auth, key)["reuse"] == []
    for header in ("", "v2", base[:-1], base + ".extra"):
        assert transfer(full, header, b"a", b"key") == full
    same = transfer(full, base, b"a", b"key")
    assert same["reuse"] == list(SECTIONS)
    assert same["data"]["paired_paper"] == full["paired_paper"]
    assert same["data"]["paired_quotes"] == full["paired_quotes"]
    changed = dict(full, daily={"status": "expired"}, generated="second")
    for name in ("study", "paired_paper", "paired_quotes"):
        del changed[name]
    delta = transfer(changed, base, b"a", b"key")
    assert delta["cursor"] != base
    assert set(delta["data"]) == {"daily", "schema", "generated"}
    assert {**delta["data"], **{k: full[k] for k in delta["reuse"]}} == changed
