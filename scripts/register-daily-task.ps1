# 注册 Windows 定时任务：每个交易日北京时间早上自动运行 scripts\daily.ps1
#
#   powershell -ExecutionPolicy Bypass -File scripts\register-daily-task.ps1
#   powershell -ExecutionPolicy Bypass -File scripts\register-daily-task.ps1 -BeijingTime 07:00
#
# 删除任务：Unregister-ScheduledTask -TaskName prism-trader-daily
#
# 时间按北京时间给出，脚本会换算成这台电脑的本地时间。
# 北京时间周二到周六早上运行，覆盖美股和港股周一到周五的收盘。
# 美国夏令时切换（3 月、11 月）后，本地时间对应的北京时间会差 1 小时，
# 但仍在美股收盘之后（美股收盘是北京时间 4:00 或 5:00），不影响使用；想保持准确可以重新运行本脚本。

param(
    [string]$BeijingTime = "06:30",
    [string]$TaskName = "prism-trader-daily"
)

$ErrorActionPreference = "Stop"
$projectDir = Split-Path -Parent $PSScriptRoot
$script = Join-Path $PSScriptRoot "daily.ps1"
$vbs = Join-Path $PSScriptRoot "run-hidden.vbs"
if (-not (Test-Path $script)) { throw "找不到 $script" }
if (-not (Test-Path $vbs)) { throw "找不到 $vbs" }

$parts = $BeijingTime.Split(":")
$hour = [int]$parts[0]
$minute = [int]$parts[1]
$beijing = [TimeZoneInfo]::FindSystemTimeZoneById("China Standard Time")

$beijingDays = @("Tuesday", "Wednesday", "Thursday", "Friday", "Saturday")
$localDays = @()
$localTime = $null
$beijingToday = [TimeZoneInfo]::ConvertTime([DateTime]::Now, $beijing).Date
foreach ($offset in 0..6) {
    $d = $beijingToday.AddDays($offset)
    if ($beijingDays -contains $d.DayOfWeek.ToString()) {
        $bj = New-Object DateTime($d.Year, $d.Month, $d.Day, $hour, $minute, 0, [DateTimeKind]::Unspecified)
        $local = [TimeZoneInfo]::ConvertTime($bj, $beijing, [TimeZoneInfo]::Local)
        $localDays += $local.DayOfWeek
        $localTime = $local
    }
}

# 通过 wscript.exe + run-hidden.vbs 彻底隐藏控制台窗口，不弹出 PowerShell 黑框
$action = New-ScheduledTaskAction -Execute "wscript.exe" `
    -Argument "//B //Nologo `"$vbs`" `"$script`"" `
    -WorkingDirectory $projectDir
$trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek $localDays -At $localTime
# 电脑当时关机或睡眠的话，开机后补跑；最长运行 1 小时
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 1)

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
    -Description "prism-trader 每日例行：拉数据、模拟盘结算与下单、对账、写日报" -Force | Out-Null

$daysText = ($localDays | ForEach-Object { $_.ToString() }) -join ", "
Write-Output "已注册定时任务 $TaskName"
Write-Output ("北京时间每周二至周六 {0}，即本机时间 {1} 的 {2}" -f $BeijingTime, $daysText, $localTime.ToString("HH:mm"))
Write-Output "立即试跑一次：Start-ScheduledTask -TaskName $TaskName"
Write-Output "查看结果：logs\ 目录下最新的日志，或 results\daily\ 下的日报"
