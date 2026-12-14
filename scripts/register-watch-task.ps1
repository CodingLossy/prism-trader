# 注册 Windows 定时任务：每 60 分钟后台静默运行 scripts\watch-sync.ps1（仅交易时段拉取并上传 Google Drive）
#
#   powershell -ExecutionPolicy Bypass -File scripts\register-watch-task.ps1
#   powershell -ExecutionPolicy Bypass -File scripts\register-watch-task.ps1 -IntervalMinutes 60
#
# 删除任务：Unregister-ScheduledTask -TaskName prism-trader-watch-sync

param(
    [int]$IntervalMinutes = 60,
    [string]$TaskName = "prism-trader-watch-sync",
    [string]$GDriveRemote = "gdrive:PrismPrivate"
)

$ErrorActionPreference = "Stop"
if ($IntervalMinutes -lt 1 -or $IntervalMinutes -gt 1440) {
    throw "IntervalMinutes 必须在 1 到 1440 之间"
}

$projectDir = Split-Path -Parent $PSScriptRoot
$script = Join-Path $PSScriptRoot "watch-sync.ps1"
$vbs = Join-Path $PSScriptRoot "run-hidden.vbs"
if (-not (Test-Path $script)) { throw "找不到 $script" }
if (-not (Test-Path $vbs)) { throw "找不到 $vbs" }

# 通过 wscript.exe + run-hidden.vbs 彻底隐藏控制台窗口，不弹出 PowerShell 黑框
$action = New-ScheduledTaskAction -Execute "wscript.exe" `
    -Argument "//B //Nologo `"$vbs`" `"$script`" -GDriveRemote `"$GDriveRemote`"" `
    -WorkingDirectory $projectDir

$startAt = (Get-Date).AddMinutes(1)
$trigger = New-ScheduledTaskTrigger -Once -At $startAt `
    -RepetitionInterval (New-TimeSpan -Minutes $IntervalMinutes) `
    -RepetitionDuration (New-TimeSpan -Days 3650)

$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 5)

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
    -Description "prism-trader 交易时段静默盯盘、脱敏导出与 Google Drive 上传" -Force | Out-Null

Write-Output "已注册静默定时任务 $TaskName（每 $IntervalMinutes 分钟检查一次，仅港美股交易时段执行，目标 $GDriveRemote）"
Write-Output "立即手动测试一次：powershell -NoProfile -ExecutionPolicy Bypass -File `"$script`" -Force"
Write-Output "查看日志：logs\watch-sync-*.log"
