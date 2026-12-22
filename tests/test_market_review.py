from pathlib import Path
from runpy import run_path

from prism_trader.paper.market_review import participation, timeline
from prism_trader.paper.shadow import demo


def test_budget_recovery_requires_confirmation():
    def state(budget, breadth, benchmark, mode="normal"):
        return participation(dict(status="evaluated", budget=budget, mode=mode,
                                  observations=[dict(session="2025-01-01", breadth=.8),
                                                dict(breadth=breadth, benchmark_return=benchmark)]))

    veto = state(0, .2, .01)
    assert veto["state"] == "空仓观察" and "变少" in veto["message"]
    assert "转正" in state(0, .8, 0)["next_step"]
    assert "下次收盘" in state(.5, .6, .01)["next_step"]
    assert "连续" in state(.5, .4, .01)["next_step"]
    assert state(1, .6, .01)["state"] == "允许参与"
    assert state(1, .6, .01, "close_only")["state"] == "只许减仓"
    for status in ("unknown", "paused"):
        assert participation(dict(status=status, message="暂停")) == dict(state=status, message="暂停")


def test_timeline_matches_targets_and_isolates_future():
    run = demo()
    data = timeline(run)
    assert len(data["frames"]) == len(run["decisions"])
    assert {d["budget"] for d in data["frames"]} == {0., .5, 1.}
    for frame in data["frames"]:
        assert abs(frame["cash"] + sum(row["target"] for row in frame["rows"]) - 1) < 1e-9
        assert frame["market"]["prior_session"] < frame["day"]
    assert all(r["signal"] < r["day"] for r in data["reviews"])
    run["decisions"][-1]["message"] = "changed"
    assert data["frames"][:-1] == timeline(run)["frames"][:-1]


def test_offline_export_escapes_script_terminators():
    script = Path(__file__).resolve().parents[1] / "scripts" / "market_review.py"
    render = run_path(str(script))["render"]
    render.__globals__["timeline"] = lambda *_: {"note": "</script><script>alert(1)</script>"}
    page = render()
    assert page.count("</script>") == 1
    assert "__REPLAY__" not in page and "default-src 'none'" in page
