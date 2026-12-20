"""Offline acceptance across collector, backup and mobile, without any production accounts."""
import json
import shutil
import subprocess
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from prism_trader import mobile_api
from prism_trader.mobile_accounts import Accounts
from prism_trader.ops import agent_daily
from scripts import check_release, node_backup, node_research, source_doctor
from scripts.verify_android_release import validate, validate_manifest


@pytest.mark.parametrize("flag", ["debuggable", "testOnly"])
def test_manifest_flags(flag):
    attribute = ("    E: application (line=56)\n"
                 "      A: android:allowBackup(0x01010280)=(type 0x12)0x0\n"
                 f"      A: android:{flag}(0x0101000f)=(type 0x12)")
    validate_manifest(attribute + "0x0")
    with pytest.raises(ValueError):
        validate_manifest(attribute + "0xffffffff")


@pytest.mark.parametrize("attribute", ["", "      A: android:allowBackup(0x01010280)=(type 0x12)0xffffffff",
                                       "      E: activity\n        A: android:allowBackup(0x01010280)=(type 0x12)0x0"])
def test_require_explicit_application_backup_opt_out(attribute):
    tree = "    E: application (line=56)\n" + attribute
    with pytest.raises(ValueError, match="backup"):
        validate_manifest(tree)
    validate_manifest(tree, previous=True)


def test_distribution_gate_rejects_wrong_build_or_signer():
    info = "package: name='com.codinglossy.prismtrader' versionCode='42' versionName='1.0.0'"
    digest = "ab" * 32
    cert = "Signer #1 certificate SHA-256 digest: " + digest
    validate(info, cert, digest, "1.0.0", 42)
    for scheme in ("V2 Signer:", "V3.0 Signer:"):
        validate(info, cert.replace("Signer #1", scheme), digest, "1.0.0", 42)
    for bad, signer in [
        (info.replace("prismtrader", "prismtrader.cloudtest"), cert),
        (info.replace("42", "41"), cert),
        (info + "\napplication-debuggable", cert),
        (info, cert + "\nSigner #1 certificate DN: CN=Prism Preview"),
        (info, cert.replace(digest, "cd" * 32)),
        (info, cert + "\n" + cert),
        (info, cert + "\n" + cert.replace("Signer #1", "V2 Signer:")),
    ]:
        with pytest.raises(ValueError):
            validate(bad, signer, digest, "1.0.0", 42)


@pytest.mark.parametrize("name", ["nested/old.prism-node.zip", "TEST.PRISM-NODE.ENC",
                                  "app/key.properties", "x/agent-us.toml", r"data\personal.csv",
                                  r"C:\private\data.csv", "../outside.csv"])
def test_exclude_private_release_inputs(name):
    assert check_release.excluded(name)
    assert not check_release.excluded("src/prism_trader/data/daily.py")


@pytest.mark.skipif(not shutil.which("node"), reason="mobile import requires Node.js")
def test_private_recovery_and_phone(tmp_path, monkeypatch):
    node = tmp_path / "node"
    app = node / "app"
    (app / "data").mkdir(parents=True)
    (node / "state").mkdir()
    accounts = Accounts(node / node_backup.ACCOUNTS)
    session = accounts.exchange(("Pair " + accounts.invite("fixture")).encode(), "old-phone")
    monkeypatch.chdir(app)
    config = source_doctor.template("US", ["PRIVATE.US"], None, "daily.csv", date(2025, 1, 1))
    Path("data/agent-us.toml").write_text(config)
    days = pd.bdate_range("2025-01-06", periods=25)
    Path("daily.csv").write_text(
        "symbol,trade_date,source,adjust,open,high,low,close\n" +
        "".join(f"{symbol},{day.date()},fixture,ratio,100,110,90,101\n"
                for day in days for symbol in ("SPY.US", "PRIVATE.US")))
    monkeypatch.setattr(agent_daily, "send_wechat", lambda *a, **kw: pytest.fail("unexpected notification"))
    for day in days[-6:]:
        stamp = day.tz_localize("UTC") + pd.Timedelta(hours=21, minutes=20)
        monkeypatch.setattr(agent_daily, "now", lambda: stamp)
        result = agent_daily.poll("US", Path("unused.duckdb"), Path("unused.toml"), "execute")
        assert result["status"] == "ok"
    assert result["weeks"][0]["sessions"] == 5
    assert result["windows"]["5"]["status"] == "ok"

    key = tmp_path / "fixture.key"
    node_backup.create_key(key)
    archive = tmp_path / "fixture.prism-node.enc"
    node_backup.encrypted_backup(archive, key, lambda p: node_backup.backup(node, p))
    target = tmp_path / "recovered"
    with node_backup.decrypt(archive, node_backup.load_cipher(key)) as verified:
        node_backup.restore(verified, target)
    recovered = Accounts(target / node_backup.ACCOUNTS)
    assert not recovered.authorized(("Bearer " + session["session"]).encode())
    assert recovered.exchange(("Pair " + recovered.invite("fixture")).encode(),
                              "new-phone")["account_id"] == session["account_id"]

    monkeypatch.chdir(target / "app")
    saved = agent_daily.poll("US", Path("unused.duckdb"), Path("unused.toml"), "status")
    assert saved == result
    node_research.publish("US", saved)
    export = tmp_path / "phone.prism.json"
    mobile_api.export_json(Path.cwd(), export, stamp.to_pydatetime())
    payload = export.read_bytes()
    for private in (b"PRIVATE.US", b"old-phone", b"new-phone", session["account_id"].encode(),
                    session["session"].encode(), b"gross_by_symbol"):
        assert private not in payload
    assert len(json.loads(payload)["paper_curves"]["US"]) == 5
    subprocess.run([shutil.which("node"), "-e", """
      const assert = require('node:assert/strict');
      const {snapshot, landingTab} = require('./bridge');
      const {paperChart} = require('./portfolio');
      const {answer} = require('./assistant');
      const data = snapshot(require('node:fs').readFileSync(0, 'utf8'));
      const now = Date.parse(data.generated);
      assert.equal(landingTab(data, now), 0);
      assert.match(answer('美股收盘简报', data, now), /研究 1 只/);
      assert.match(answer('美股收盘简报', data, now + 86400000), /过期/);
      const chart = paperChart(data.paper_curves.US, data.generated, 5);
      assert.equal(chart.count, 5);
      assert.equal(chart.strategy, 0);
      assert.ok(Math.abs(chart.benchmark - .01) < 1e-10);
    """], input=payload, check=True, timeout=20, cwd=Path(__file__).resolve().parents[1] / "mobile/app")


@pytest.mark.parametrize("wheel", [True, False])
def test_archive_notices_and_generated_content(tmp_path, wheel):
    import io
    import tarfile
    from zipfile import ZipFile

    root = Path(__file__).resolve().parents[1]
    stem = "prism_trader-0.1.0"
    archive = tmp_path / (stem + ("-py3-none-any.whl" if wheel else ".tar.gz"))
    prefix = stem + ".dist-info/licenses/" if wheel else ""
    files = {prefix + name: (root / name).read_bytes() for name in ("LICENSE", "THIRD_PARTY.md")}
    for name in ("prism_trader/dashboard/static/assets/prism.png", "prism_trader/mobile_desk.html"):
        files[name if wheel else "src/" + name] = (root / "src" / name).read_bytes()

    def check(contents):
        if wheel:
            with ZipFile(archive, "w") as out:
                for name, data in contents.items():
                    out.writestr(name, data)
        else:
            with tarfile.open(archive, "w:gz") as out:
                for name, data in contents.items():
                    member = tarfile.TarInfo(stem + "/" + name)
                    member.size = len(data)
                    out.addfile(member, io.BytesIO(data))
        check_release.check_archive(archive)

    check(files)
    with pytest.raises(SystemExit, match="content mismatch"):
        check({**files, prefix + "THIRD_PARTY.md": b"placeholder"})
    with pytest.raises(SystemExit, match="credential assignment") as error:
        check({**files, "generated.txt": b"PRISM_DAILY_KEY=" + b"x" * 32})
    assert "x" * 32 not in str(error.value)
    with pytest.raises(SystemExit, match="Unexpected release file"):
        check({**files, prefix + "license": b"duplicate"})
    files["NOT-A-LICENSE"] = files.pop(prefix + "LICENSE")
    with pytest.raises(SystemExit, match="Missing .*LICENSE"):
        check(files)
