# Preview by default. Windows Task Scheduler runs the local interpreter without a console.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet("US", "HK")]
    [string]$Market,
    [switch]$Install
)

$ErrorActionPreference = "Stop"
$Market = $Market.ToUpperInvariant()
$project = Split-Path -Parent $PSScriptRoot
$python = Join-Path $project ".venv\Scripts\python.exe"
$pythonw = Join-Path $project ".venv\Scripts\pythonw.exe"
$name = "Prism-Agent-$Market"
if (-not (Test-Path -LiteralPath $pythonw -PathType Leaf)) {
    throw "Missing .venv. Run uv sync first."
}
Push-Location -LiteralPath $project
try {
    & $python -m prism_trader.cli agent-daily --market $Market
    if ($LASTEXITCODE -ne 0) { throw "Invalid task configuration" }
} finally {
    Pop-Location
}
if (-not $Install) {
    Write-Output "Preview only. Add -Install to register $name every 30 minutes."
    return
}
$action = New-ScheduledTaskAction -Execute $pythonw -WorkingDirectory $project `
    -Argument "-m prism_trader.cli agent-daily --market $Market --execute"
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) `
    -RepetitionInterval (New-TimeSpan -Minutes 30)
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable `
    -ExecutionTimeLimit (New-TimeSpan -Hours 2)
Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Settings $settings `
    -Description "Prism local research and paper account review ($Market)" | Out-Null
Write-Output "Registered $name. Check with: uv run prism-trader agent-daily --market $Market --status"
