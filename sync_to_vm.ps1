<#
.SYNOPSIS
Copy this project from Windows to the Ubuntu VM in one step.

.DESCRIPTION
Packs the project files (source, tests, scripts, guides, CI), copies them to the
VM, and applies them there with tools/sync_apply.sh. VM-only data is never
overwritten: runs/, observations/, adoptions/, generation logs, build output, and
an existing robot.conf. The VM refuses the sync while a generation is running or
if an adopted controller would be overwritten, unless -Force is used. After
copying, it makes robot.sh executable and rebuilds the workspace if the source
changed.

.EXAMPLE
.\sync_to_vm.ps1

.EXAMPLE
.\sync_to_vm.ps1 -Force
#>
[CmdletBinding()]
param(
    # SSH login for the VM.
    [string]$Server = 'azureuser@130.131.248.86',
    # Workspace folder in the VM user's home directory.
    [string]$RemoteDir = 'simple_robot_selfcode_ws',
    # Sync even while a generation runs or when an adopted controller would be overwritten.
    [switch]$Force
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$root = $PSScriptRoot
$items = @(
    'src', 'tests', 'tools', '.github',
    'improve.py', 'trial_metrics.py', 'robot.sh', 'robot.conf',
    'Dockerfile.test', '.dockerignore', '.gitignore', '.gitattributes',
    'README.md', 'PROJECT_GUIDE.md', 'REMOTE_DESKTOP_SETUP.md', 'AUTOMATION.md'
)

if ($RemoteDir -notmatch '^[A-Za-z0-9._-]+$') {
    throw "RemoteDir must be a single folder name in the VM home directory, such as simple_robot_selfcode_ws."
}
foreach ($tool in 'tar', 'scp', 'ssh') {
    if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) {
        throw "$tool was not found. It ships with Windows 10 and 11 (OpenSSH Client and tar)."
    }
}
$missing = @($items | Where-Object { -not (Test-Path -LiteralPath (Join-Path $root $_)) })
if ($missing.Count -gt 0) {
    throw "Missing project files: $($missing -join ', ')"
}

$id = [guid]::NewGuid().ToString('N').Substring(0, 12)
$archive = Join-Path $env:TEMP "robot-sync-$id.tgz"
$remoteArchive = "/tmp/robot-sync-$id.tgz"
$remoteStaging = "/tmp/robot-sync-$id"
$forceFlag = if ($Force) { 1 } else { 0 }

try {
    Write-Host "1/3 Packing project files..."
    & tar -czf $archive -C $root --exclude=__pycache__ --exclude=*.pyc @items
    if ($LASTEXITCODE -ne 0) { throw "tar failed (exit $LASTEXITCODE)." }

    Write-Host "2/3 Copying to $Server (enter your SSH password if asked)..."
    & scp -q $archive "${Server}:$remoteArchive"
    if ($LASTEXITCODE -ne 0) { throw "scp failed (exit $LASTEXITCODE). Check that 'ssh $Server' works." }

    Write-Host "3/3 Applying on the VM (enter your SSH password if asked)..."
    $remote = "mkdir -p $remoteStaging && tar -xzf $remoteArchive -C $remoteStaging && " +
        "bash $remoteStaging/tools/sync_apply.sh $remoteStaging $RemoteDir $forceFlag; " +
        "status=`$?; rm -rf $remoteStaging $remoteArchive; exit `$status"
    & ssh $Server $remote
    $code = $LASTEXITCODE
    if ($code -eq 3) { throw "The VM refused the sync for safety; see the reason above." }
    if ($code -ne 0) { throw "The sync did not complete on the VM (exit $code); see the messages above." }
    Write-Host "Done."
}
finally {
    Remove-Item -LiteralPath $archive -ErrorAction SilentlyContinue
}
