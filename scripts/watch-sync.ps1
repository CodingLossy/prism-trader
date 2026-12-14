# prism-trader 盘中盯盘与 Google Drive 脱敏同步脚本（由 Windows 任务计划程序静默调用或手动调用）
#
#   powershell -ExecutionPolicy Bypass -File scripts\watch-sync.ps1 -Force
#
# 做的事：检查是否处于港股或美股交易时段 → 单次盯盘扫描并归档事件 →
#        导出脱敏 prism.txt / prism.html / latest.prism.json → 通过 rclone 覆盖上传到 Google Drive
# 绝不上传 .env、config/watch.toml、data/watch_state.json 或数据库文件。

param(
    [string]$ProjectDir = (Split-Path -Parent $PSScriptRoot),
    [string]$GDriveRemote = "gdrive:PrismPrivate",
    [switch]$SkipWatch,
    [switch]$Force
)

$ErrorActionPreference = "Continue"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"

# 仅在港股或美股常规交易时段（含前后 10 分钟缓冲）执行，休市与周末直接静默退出
if (-not $Force) {
    $bjTz = [TimeZoneInfo]::FindSystemTimeZoneById("China Standard Time")
    $bjNow = [TimeZoneInfo]::ConvertTime([DateTime]::Now, $bjTz)
    $dow = $bjNow.DayOfWeek
    $mins = $bjNow.Hour * 60 + $bjNow.Minute
    $isWeekday = $dow -in @([DayOfWeek]::Monday, [DayOfWeek]::Tuesday, [DayOfWeek]::Wednesday, [DayOfWeek]::Thursday, [DayOfWeek]::Friday)
    $isTueToSat = $dow -in @([DayOfWeek]::Tuesday, [DayOfWeek]::Wednesday, [DayOfWeek]::Thursday, [DayOfWeek]::Friday, [DayOfWeek]::Saturday)

    # 港股：周一至周五 北京时间 09:20-16:10
    $inHK = $isWeekday -and ($mins -ge (9 * 60 + 20)) -and ($mins -le (16 * 60 + 10))
    # 美股（覆盖冬夏令时）：周一至周五 21:20-23:59 或 周二至周六 00:00-05:10
    $inUS = ($isWeekday -and ($mins -ge (21 * 60 + 20))) -or ($isTueToSat -and ($mins -le (5 * 60 + 10)))

    if (-not ($inHK -or $inUS)) {
        exit 0
    }
}

Set-Location $ProjectDir
$logDir = Join-Path $ProjectDir "logs"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$logFile = Join-Path $logDir ("watch-sync-" + (Get-Date -Format "yyyyMMdd") + ".log")
$stamp = Get-Date -Format "yyyy-MM-dd HH:mm:ss"

function Write-Log {
    param([string]$Message)
    $line = "[$stamp] $Message"
    Add-Content -Path $logFile -Value $line -Encoding utf8
    Write-Output $line
}

$uv = (Get-Command uv -ErrorAction SilentlyContinue).Source
if (-not $uv) { $uv = Join-Path $env:USERPROFILE ".local\bin\uv.exe" }
if (-not (Test-Path $uv)) {
    Write-Log "找不到 uv：$uv"
    exit 2
}

$code = 0

if (-not $SkipWatch) {
    $watchOut = & $uv run prism-trader watch --once --event-db data/observations.sqlite 2>&1 | Out-String
    $watchCode = $LASTEXITCODE
    Write-Log ("watch --once exit=$watchCode " + ($watchOut.Trim()))
    if ($watchCode -ne 0) { $code = $watchCode }
}

$mobileDir = Join-Path $ProjectDir "results\mobile"
New-Item -ItemType Directory -Force -Path $mobileDir | Out-Null

$exportOut = & $uv run python src/prism_trader/mobile.py --out $mobileDir 2>&1 | Out-String
$exportCode = $LASTEXITCODE
Write-Log ("mobile.py export exit=$exportCode " + ($exportOut.Trim()))
if ($code -eq 0 -and $exportCode -ne 0) { $code = $exportCode }

$latestJson = Join-Path $mobileDir "latest.prism.json"
if (Test-Path $latestJson) { Remove-Item -Force $latestJson }
$exportJsonOut = & $uv run python -m prism_trader.mobile_api --export-json $latestJson 2>&1 | Out-String
$exportJsonCode = $LASTEXITCODE
Write-Log ("mobile_api export-json exit=$exportJsonCode " + ($exportJsonOut.Trim()))
if ($code -eq 0 -and $exportJsonCode -ne 0) { $code = $exportJsonCode }

if ($GDriveRemote) {
    $rclone = (Get-Command rclone -ErrorAction SilentlyContinue).Source
    if (-not $rclone) { $rclone = Join-Path $env:USERPROFILE "scoop\shims\rclone.exe" }
    $remoteName = ($GDriveRemote -split ":")[0] + ":"
    if (Test-Path $rclone) {
        $remotes = & $rclone listremotes 2>$null
        if ($remotes -contains $remoteName) {
            foreach ($name in @("prism.txt", "prism.html", "latest.prism.json")) {
                $localFile = Join-Path $mobileDir $name
                if (Test-Path $localFile) {
                    $upOut = & $rclone copyto $localFile "$GDriveRemote/$name" 2>&1 | Out-String
                    $upCode = $LASTEXITCODE
                    Write-Log ("rclone copyto $name exit=$upCode " + ($upOut.Trim()))
                    if ($code -eq 0 -and $upCode -ne 0) { $code = $upCode }
                }
            }
        } else {
            Write-Log "未找到 rclone 远端 $remoteName，跳过上传。请先运行 rclone config 授权。"
        }
    } else {
        Write-Log "未找到 rclone，跳过上传。"
    }
}

exit $code
