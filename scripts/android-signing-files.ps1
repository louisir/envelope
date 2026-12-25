# Shared by the release keystore and update-manifest writers. Keep the lock
# file in the ignored signing directory so all processes lock the same inode.
function Enter-AndroidSigningLock([string]$Directory) {
    [IO.Directory]::CreateDirectory($Directory) | Out-Null
    $path = Join-Path $Directory '.signing.lock'
    $timer = [Diagnostics.Stopwatch]::StartNew()
    while ($true) {
        try {
            return [IO.File]::Open($path, [IO.FileMode]::OpenOrCreate, [IO.FileAccess]::ReadWrite, [IO.FileShare]::None)
        } catch [IO.IOException] {
            if ($timer.Elapsed.TotalSeconds -ge 60) { throw "Timed out acquiring signing lock: $path" }
            Start-Sleep -Milliseconds 100
        }
    }
}

function Write-AndroidSigningFile([string]$Path, [byte[]]$Bytes) {
    $stream = [IO.File]::Open($Path, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::None)
    try {
        $stream.Write($Bytes, 0, $Bytes.Length)
        $stream.Flush($true)
    } finally { $stream.Dispose() }
}

function Install-AndroidSigningPair {
    param(
        [string]$FirstSource, [string]$FirstTarget,
        [string]$SecondSource, [string]$SecondTarget,
        [switch]$Replace
    )
    # Both staged files must be complete before changing an existing pair.
    foreach ($source in $FirstSource, $SecondSource) {
        if (-not [IO.File]::Exists($source) -or ([IO.FileInfo]::new($source)).Length -eq 0) {
            throw 'Signing key generation did not produce a complete pair.'
        }
    }
    $backup = "$FirstSource.previous"
    $replaceFirst = $Replace -and [IO.File]::Exists($FirstTarget)
    if ($replaceFirst) { [IO.File]::Replace($FirstSource, $FirstTarget, $backup) }
    else { [IO.File]::Move($FirstSource, $FirstTarget) }
    try {
        if ($Replace -and [IO.File]::Exists($SecondTarget)) {
            [IO.File]::Replace($SecondSource, $SecondTarget, [Management.Automation.Language.NullString]::Value)
        } else {
            [IO.File]::Move($SecondSource, $SecondTarget)
        }
    } catch {
        if ($replaceFirst) {
            [IO.File]::Replace($backup, $FirstTarget, [Management.Automation.Language.NullString]::Value)
        } else {
            [IO.File]::Delete($FirstTarget)
        }
        throw
    }
    if ($replaceFirst) { [IO.File]::Delete($backup) }
}
