"""Exercise real encrypted archives with an isolated PowerShell scheduler stub."""
import hashlib
import os
from pathlib import Path
import shutil
import subprocess

import pytest

from prism_trader.mobile_accounts import Accounts
from scripts import node_backup as cli


def test_scheduled_pull_checks_key_before_ssh(tmp_path, monkeypatch):
    dest = tmp_path / "backups"
    dest.mkdir()
    key = tmp_path / "secret.key"
    cli.create_key(key)
    digest = hashlib.sha256(key.read_bytes()).hexdigest()
    archive = dest / "node.prism-node.enc"
    monkeypatch.setattr(cli, "pull", lambda *_: pytest.fail("unexpected connection"))

    def attempt(path):
        monkeypatch.setattr(cli.sys, "argv", ["backup", str(archive), "--pull", "fixture",
                                             "--key-file", str(path), "--scheduled-key-hash", digest])
        cli.main()

    nested = dest / "nested"
    nested.mkdir()
    hidden = nested / "key.key"
    key.rename(hidden)
    with pytest.raises(SystemExit):
        attempt(hidden)
    cli.create_key(key)
    with pytest.raises(ValueError, match="unexpected recovery key"):
        attempt(key)
    assert not archive.exists()


@pytest.mark.skipif(not shutil.which("pwsh"), reason="requires PowerShell 7")
def test_schedule_migration(tmp_path):
    root = tmp_path / "source"
    (root / "state").mkdir(parents=True)
    Accounts(root / cli.ACCOUNTS).invite("fixture")
    dest = tmp_path / "backup folder"
    dest.mkdir()
    key = tmp_path / "test recovery.key"
    cli.create_key(key)
    archive = dest / "fixture-20261219-063000.prism-node.enc"

    def produce(path):
        assert not path.resolve().is_relative_to(dest.resolve())
        cli.backup(root, path)

    cli.encrypted_backup(archive, key, produce)
    script = Path(cli.__file__).with_name("register-node-backup.ps1").resolve()
    env = dict(os.environ, TRIAL=str(archive), KEYFILE=str(key), SCRIPTFILE=str(script))
    command = r"""
    $ErrorActionPreference = "Stop"
    Import-Module Microsoft.PowerShell.Management,Microsoft.PowerShell.Utility
    $PSModuleAutoLoadingPreference = 'None'
    $project = Split-Path -Parent (Split-Path -Parent $env:SCRIPTFILE)
    $dest = Split-Path -Parent $env:TRIAL
    $legacy = '-NoProfile -NonInteractive -WindowStyle Hidden -File "{0}" -AliasName "fixture" -Destination "{1}" -Run' -f $env:SCRIPTFILE, $dest
    $options = @{AliasName='fixture'; Destination=$dest; KeyFile=$env:KEYFILE; TrialArchive=$env:TRIAL}
    function New-ScheduledTaskAction($Execute,$Argument,$WorkingDirectory) {
        @{Execute=$Execute; Arguments=$Argument; WorkingDirectory=$WorkingDirectory}
    }
    function Get-ScheduledTask($TaskPath,$TaskName) {
        $old = New-ScheduledTaskAction (Join-Path $PSHOME 'pwsh.exe') $legacy $project
        if ($env:CASE -eq 'foreign') { $old.Arguments += ' -Other' }
        @{State=$(if ($env:CASE -eq 'busy') {'Running'} else {'Ready'}); Actions=@($old)}
    }
    function Test-BackupAction($TaskName,$Action) {
        Write-Output 'scheduler write' | Out-Host
        if ($TaskName -ne 'Prism-Backup-fixture') { throw 'bad task' }
        $expected = $legacy + ' -KeyFile "' + $env:KEYFILE + '" -ExpectedKeyHash ' + (Get-FileHash $env:KEYFILE).Hash
        if ($Action.Arguments -cne $expected) { throw 'wrong arguments' }
    }
    function Set-ScheduledTask($TaskPath,$TaskName,$Action) {
        if ($TaskPath -ne '\' -or $args.Count -or $env:CASE -eq 'install') { throw 'bad update' }
        Test-BackupAction $TaskName $Action
    }
    function New-ScheduledTaskTrigger([switch]$Daily,$At) { if ($Daily) { return $At } }
    function New-ScheduledTaskSettingsSet { return 'settings' }
    function Register-ScheduledTask($TaskName,$Action,$Trigger,$Settings) {
        if ($env:CASE -ne 'install' -or $Trigger -ne '06:30' -or $Settings -ne 'settings') { throw 'bad install' }
        Test-BackupAction $TaskName $Action
    }
    if ($env:CASE -eq 'missing') { $options.Remove('KeyFile') }
    if ($env:CASE -eq 'install') { & $env:SCRIPTFILE @options -Install }
    else { & $env:SCRIPTFILE @options -Migrate }
    """

    def run(case):
        result = subprocess.run(["pwsh", "-NoProfile", "-NonInteractive", "-Command", command],
                                env=dict(env, CASE=case), capture_output=True, timeout=45)
        valid = case in ("valid", "install")
        assert (result.returncode == 0) == valid, result.stderr
        assert (b"scheduler write" in result.stdout) == valid

    for case in ("valid", "install", "busy", "foreign", "missing"):
        run(case)
    archive.write_bytes(archive.read_bytes()[:-1])
    run("damaged")
