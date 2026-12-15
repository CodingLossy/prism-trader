# prism-trader 每日例行任务（由 Windows 任务计划程序调用，也可以手动运行）
#
#   powershell -ExecutionPolicy Bypass -File scripts\daily.ps1
#
# 做的事：拉最新数据 → 结算昨天的模拟盘订单 → 按最新收盘生成新订单 → 对账 → 写日报
# 日志在 logs\，日报在 results\daily\。出错、触发熔断或有新成交时弹出 Windows 通知。

param(
    [string]$ProjectDir = (Split-Path -Parent $PSScriptRoot),
    [string]$GDriveRemote = "gdrive:PrismPrivate",
    [string[]]$StudySymbols = @("AAPL.US", "700.HK"),
    [string]$StudyForm = "10-Q"
)

$ErrorActionPreference = "Continue"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"

function Show-Toast {
    param([string]$Title, [string]$Text)
    try {
        [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
        [Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null
        $t = [System.Security.SecurityElement]::Escape($Title)
        $b = [System.Security.SecurityElement]::Escape($Text)
        $xml = New-Object Windows.Data.Xml.Dom.XmlDocument
        $xml.LoadXml("<toast><visual><binding template='ToastGeneric'><text>$t</text><text>$b</text></binding></visual></toast>")
        $toast = New-Object Windows.UI.Notifications.ToastNotification $xml
        # 借用 Windows PowerShell 自带的应用 ID 显示通知，不需要安装任何模块
        $appId = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
        [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($appId).Show($toast)
    } catch {
        Write-Warning "弹出通知失败（不影响任务本身）：$_"
    }
}

Set-Location $ProjectDir
$logDir = Join-Path $ProjectDir "logs"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$logFile = Join-Path $logDir ("daily-" + (Get-Date -Format "yyyyMMdd-HHmmss") + ".log")

# 定时任务里 PATH 可能不完整，找不到 uv 时用默认安装位置
$uv = (Get-Command uv -ErrorAction SilentlyContinue).Source
if (-not $uv) { $uv = Join-Path $env:USERPROFILE ".local\bin\uv.exe" }
if (-not (Test-Path $uv)) {
    "找不到 uv：$uv" | Out-File -FilePath $logFile -Encoding utf8
    Show-Toast "prism-trader 每日任务失败" "找不到 uv，请检查安装。日志：$logFile"
    exit 2
}

$output = & $uv run prism-trader daily --screen-pool config/screen.json --verify-screen-moves 2>&1 | Out-String
$code = $LASTEXITCODE
# 保留原任务的失败状态。研究依赖或行情失败时仍保留日报。
$research = & $uv run --with exchange-calendars==4.13.4 python -m prism_trader.research_sync --verify-moves 2>&1 | Out-String
if ($code -eq 0 -and $LASTEXITCODE -ne 0) { $code = $LASTEXITCODE }
$output += [Environment]::NewLine + $research

# 导出脱敏手机研究页与个人版离线快照，并按需上传到 Google Drive（未配置 rclone 远端时安全跳过）
$mobileDir = Join-Path $ProjectDir "results\mobile"
New-Item -ItemType Directory -Force -Path $mobileDir | Out-Null
$phoneHtml = Join-Path $mobileDir "phone.html"
$latestJson = Join-Path $mobileDir "latest.prism.json"
if (Test-Path $phoneHtml) { Remove-Item -Force $phoneHtml }
if (Test-Path $latestJson) { Remove-Item -Force $latestJson }
$exportOut = & $uv run python -m prism_trader.mobile_api --export $phoneHtml 2>&1 | Out-String
$exportCode = $LASTEXITCODE
$output += [Environment]::NewLine + "[mobile_api export exit=$exportCode]" + [Environment]::NewLine + $exportOut

$jsonArgs = @("run", "python", "-m", "prism_trader.mobile_api")
foreach ($sym in $StudySymbols) {
    if ($sym -and $sym.Trim()) { $jsonArgs += @("--study", $sym.Trim()) }
}
if ($StudySymbols.Count -gt 0 -and $StudyForm) {
    $jsonArgs += @("--form", $StudyForm)
}
$journalBackup = Join-Path $ProjectDir "data\prism-journal-backup.json"
if ($StudySymbols.Count -gt 0 -and (Test-Path $journalBackup)) {
    $jsonArgs += @("--journal", $journalBackup)
}
$jsonArgs += @("--export-json", $latestJson)
$exportJsonOut = & $uv @jsonArgs 2>&1 | Out-String
$exportJsonCode = $LASTEXITCODE
if ($exportJsonCode -ne 0 -and $StudySymbols.Count -gt 0) {
    if (Test-Path $latestJson) { Remove-Item -Force $latestJson }
    $fallbackOut = & $uv run python -m prism_trader.mobile_api --export-json $latestJson 2>&1 | Out-String
    $exportJsonCode = $LASTEXITCODE
    $exportJsonOut += [Environment]::NewLine + "[fallback base export-json exit=$exportJsonCode]" + [Environment]::NewLine + $fallbackOut
}
$output += [Environment]::NewLine + "[mobile_api export-json exit=$exportJsonCode]" + [Environment]::NewLine + $exportJsonOut

if ($GDriveRemote) {
    $rclone = (Get-Command rclone -ErrorAction SilentlyContinue).Source
    if (-not $rclone) { $rclone = Join-Path $env:USERPROFILE "scoop\shims\rclone.exe" }
    $remoteName = ($GDriveRemote -split ":")[0] + ":"
    if (Test-Path $rclone) {
        $remotes = & $rclone listremotes 2>$null
        if ($remotes -contains $remoteName) {
            foreach ($pair in @(
                @{ File = $phoneHtml; Name = "phone.html"; Ok = ($exportCode -eq 0) },
                @{ File = $latestJson; Name = "latest.prism.json"; Ok = ($exportJsonCode -eq 0) }
            )) {
                if ($pair.Ok -and (Test-Path $pair.File)) {
                    $uploadOut = & $rclone copyto $pair.File "$GDriveRemote/$($pair.Name)" 2>&1 | Out-String
                    $uploadCode = $LASTEXITCODE
                    $output += [Environment]::NewLine + "[rclone upload $($pair.Name) exit=$uploadCode] $uploadOut"
                    if ($code -eq 0 -and $uploadCode -ne 0) { $code = $uploadCode }
                }
            }
        } else {
            $output += [Environment]::NewLine + "[rclone] 未找到远端 $remoteName，跳过上传。请先运行 rclone config 授权。"
        }
    } else {
        $output += [Environment]::NewLine + "[rclone] 未找到 rclone，跳过上传。"
    }
}

$output | Out-File -FilePath $logFile -Encoding utf8
Write-Output $output

# 读最新的日报，决定要不要弹通知
$report = Get-ChildItem (Join-Path $ProjectDir "results\daily") -Filter *.json -ErrorAction SilentlyContinue |
    Sort-Object LastWriteTime -Descending | Select-Object -First 1
$fills = 0
$orders = 0
if ($report) {
    $json = Get-Content $report.FullName -Raw -Encoding UTF8 | ConvertFrom-Json
    foreach ($p in $json.paper) {
        $fills += @($p.fills).Count
        $orders += [int]$p.submitted
    }
}

function Send-MobileAlert {
    param([string]$Title, [string]$Body)
    try {
        $env:PRISM_ALERT_TITLE = $Title
        $env:PRISM_ALERT_BODY = $Body
        & $uv run python -c "import os; from prism_trader.watch.notify import send_wechat; send_wechat(os.environ['PRISM_ALERT_TITLE'], os.environ['PRISM_ALERT_BODY'])" 2>$null | Out-Null
    } catch {
        Write-Warning "手机告警推送失败（不影响任务本身）：$_"
    } finally {
        Remove-Item Env:PRISM_ALERT_TITLE -ErrorAction SilentlyContinue
        Remove-Item Env:PRISM_ALERT_BODY -ErrorAction SilentlyContinue
    }
}

if ($code -ne 0) {
    $alertTitle = "prism-trader：每日任务需要处理"
    $alertBody = "每日任务返回非零退出码 ($code)，可能是行情/财报缺失、网络异常或触发熔断。`n日志：$logFile"
    Show-Toast "prism-trader：需要处理" "每日任务有错误（可能是拉数据失败或触发了熔断）。日志：$logFile"
    Send-MobileAlert $alertTitle $alertBody
} elseif ($fills -gt 0 -or $orders -gt 0) {
    $alertTitle = "prism-trader：模拟盘有动作"
    $alertBody = "今日成交 $fills 笔，新订单 $orders 笔。详情见 results\daily\、看板或 Google Drive 中的 phone.html。"
    Show-Toast "prism-trader：模拟盘有动作" "今日成交 $fills 笔，新订单 $orders 笔。详情见 results\daily\ 或看板。"
    Send-MobileAlert $alertTitle $alertBody
}
exit $code
