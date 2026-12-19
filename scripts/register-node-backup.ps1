#requires -Version 7.0
[CmdletBinding()]
param(
    [Parameter(Mandatory)][ValidatePattern('^[a-zA-Z0-9][a-zA-Z0-9._-]*$')][string]$AliasName,
    [Parameter(Mandatory)][string]$Destination,
    [ValidateNotNullOrEmpty()][string]$KeyFile,
    [ValidateNotNullOrEmpty()][string]$TrialArchive,
    [ValidatePattern('^[a-fA-F0-9]{64}$')][string]$ExpectedKeyHash,
    [switch]$Install,
    [switch]$Migrate,
    [switch]$Run
)
$ErrorActionPreference = "Stop"
if ([int]$Install.IsPresent + [int]$Migrate.IsPresent + [int]$Run.IsPresent -gt 1) {
    throw "Choose only one of -Install, -Migrate or -Run"
}
$project = Split-Path -Parent $PSScriptRoot
$python = Join-Path $project ( $IsWindows ? '.venv\Scripts\python.exe' : '.venv/bin/python' )
$backup = Join-Path $PSScriptRoot 'node_backup.py'
$folder = Get-Item -LiteralPath $Destination
if (!$folder.PSIsContainer -or $folder.PSProvider.Name -ne 'FileSystem' -or !(Test-Path -LiteralPath $python)) {
    throw "Expected a private backup directory and installed project environment"
}
$path = $folder.FullName
$name = "Prism-Backup-$AliasName"
$extra = @()
$suffix = ".prism-node.zip"
if ($Install -or $Migrate) {
    if (!$KeyFile -or !$TrialArchive) { throw "Provide -KeyFile and -TrialArchive before scheduling" }
} elseif ($TrialArchive) { throw "Use -TrialArchive with -Install or -Migrate" }
if ($ExpectedKeyHash -and (!$Run -or !$KeyFile)) { throw "Expected a scheduled encrypted run" }
if ($KeyFile) {
    $item = Get-Item -LiteralPath $KeyFile
    if ($item -isnot [System.IO.FileInfo] -or $item.Length -ne 32) {
        throw "Invalid recovery key file"
    }
    if (!$ExpectedKeyHash) {
        $ExpectedKeyHash = (Get-FileHash -LiteralPath $item.FullName -Algorithm SHA256).Hash
        if (!$ExpectedKeyHash) { throw "Cannot read recovery key" }
    }
    $extra = @('--key-file', $item.FullName, '--scheduled-key-hash', $ExpectedKeyHash)
    $suffix = ".prism-node.enc"
}
if ($Run) {
    $archive = Join-Path $path ("$AliasName-" + (Get-Date -Format yyyyMMdd-HHmmss) + $suffix)
    & $python $backup $archive --pull $AliasName @extra
    if ($LASTEXITCODE -ne 0) { throw "Backup failed" }
    return
}
if (!$Install -and !$Migrate) {
    Write-Output "Preview: $name daily 06:30 local -> $path (*$suffix)"
    return
}
$trial = Get-Item -LiteralPath $TrialArchive
if ($trial -isnot [System.IO.FileInfo] -or $trial.DirectoryName -ne $path -or
    $trial.LinkType -or $trial.Name -cnotmatch ('^' + [regex]::Escape($AliasName) + '-[0-9]{8}-[0-9]{6}\.prism-node\.enc$')) {
    throw "Expected an encrypted trial from this alias and destination"
}
& $python $backup $trial.FullName --verify @extra
if ($LASTEXITCODE -ne 0) { throw "Trial restore failed" }

$legacy = '-NoProfile -NonInteractive -WindowStyle Hidden -File "{0}" -AliasName "{1}" -Destination "{2}" -Run' -f $PSCommandPath, $AliasName, $path
$argsText = $legacy + ' -KeyFile "' + $item.FullName + '" -ExpectedKeyHash ' + $ExpectedKeyHash
$action = New-ScheduledTaskAction -Execute (Join-Path $PSHOME 'pwsh.exe') -Argument $argsText -WorkingDirectory $project
if ($Migrate) {
    $task = Get-ScheduledTask -TaskPath '\' -TaskName $name
    if ($task.State -notin 'Ready','Disabled' -or $task.Actions.Count -ne 1 -or
        $task.Actions[0].Execute -ne $action.Execute -or $task.Actions[0].Arguments -ne $legacy -or
        $task.Actions[0].WorkingDirectory -ne $project) {
        throw "Expected an idle legacy plaintext task for this project, alias and destination"
    }
    Set-ScheduledTask -TaskPath '\' -TaskName $name -Action $action | Out-Null
    return
}
$trigger = New-ScheduledTaskTrigger -Daily -At '06:30'
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 10)
Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Settings $settings | Out-Null
