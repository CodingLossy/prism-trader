[CmdletBinding()]
param(
    [Parameter(Mandatory)][ValidatePattern('^[a-zA-Z0-9][a-zA-Z0-9._-]*$')][string]$AliasName,
    [Parameter(Mandatory)][string]$Destination,
    [ValidateNotNullOrEmpty()][string]$KeyFile,
    [switch]$Install,
    [switch]$Run
)
#requires -Version 7.0
$ErrorActionPreference = "Stop"
if ($Install -and $Run) { throw "Choose either -Install or -Run" }
$project = Split-Path -Parent $PSScriptRoot
$python = Join-Path $project '.venv\Scripts\python.exe'
$folder = Get-Item -LiteralPath $Destination
if (!$folder.PSIsContainer -or $folder.PSProvider.Name -ne 'FileSystem' -or !(Test-Path -LiteralPath $python)) {
    throw "Expected a private backup directory and installed project environment"
}
$path = $folder.FullName
$extra = @()
$suffix = ".prism-node.zip"
if ($PSBoundParameters.ContainsKey('KeyFile')) {
    $item = Get-Item -LiteralPath $KeyFile
    if ($item.PSIsContainer -or $item.Length -ne 32) { throw "Invalid recovery key file" }
    $extra = @('--key-file', $item.FullName)
    $suffix = ".prism-node.enc"
}
if ($Run) {
    $archive = Join-Path $path ("$AliasName-" + (Get-Date -Format yyyyMMdd-HHmmss) + $suffix)
    & $python (Join-Path $PSScriptRoot 'node_backup.py') $archive --pull $AliasName @extra
    if ($LASTEXITCODE -ne 0) { throw "Backup failed" }
    return
}
$name = "Prism-Backup-$AliasName"
if (!$Install) { Write-Output "Preview: $name daily 06:30 local -> $path (*$suffix)"; return }
$argsText = '-NoProfile -NonInteractive -WindowStyle Hidden -File "{0}" -AliasName "{1}" -Destination "{2}" -Run' -f $PSCommandPath, $AliasName, $path
if ($extra.Count) { $argsText += ' -KeyFile "' + $item.FullName + '"' }
$action = New-ScheduledTaskAction -Execute (Join-Path $PSHOME 'pwsh.exe') -Argument $argsText -WorkingDirectory $project
$trigger = New-ScheduledTaskTrigger -Daily -At '06:30'
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 10)
Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Settings $settings | Out-Null
