"""Exercise actual writes with strict redirected Windows console encoding."""
import io
import sys

from prism_trader.cli import main


def test_demo_gbk_output_and_readback(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "pool.toml").write_text(
        '[pools.default]\ndescription="CLI test"\nsymbols=["ORBIT.US","BAY.US"]\n',
        encoding="utf8",
    )
    buf = io.BytesIO()
    stream = io.TextIOWrapper(buf, encoding="gbk", errors="strict", write_through=True)
    args = ["--db", "demo.duckdb", "--pools-file", "pool.toml"]
    with monkeypatch.context() as patch:
        patch.setattr(sys, "stdout", stream)
        assert main([*args, "demo-data", "--start", "2026-01-05", "--end", "2026-01-13"]) == 0
        assert main([*args, "coverage"]) == 0
    text = buf.getvalue().decode("gbk")
    assert "假行情" in text
    for symbol in ("ORBIT.US", "BAY.US"):
        rows = [line.split() for line in text.splitlines() if line.strip().startswith(symbol)]
        assert {(r[1], r[2]) for r in rows} == {("forward", "7"), ("none", "7"), ("ratio", "7")}
