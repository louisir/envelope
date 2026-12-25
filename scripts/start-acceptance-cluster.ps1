#requires -Version 7.0
# Foreground only. The fixture exits on cluster/stop or before the 24 h
# identity/config deadline. No device operations or system trust changes.
[CmdletBinding(DefaultParameterSetName = 'Serve')]
param(
    [Parameter(Mandatory)]
    [ValidatePattern('^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$')]
    [string]$RunId,
    [Parameter(ParameterSetName = 'Serve')]
    [switch]$CheckOnly,
    # Run a previously measured, hash-pinned fixture against a fresh data
    # directory on the repo volume. live05 through live09 place their lab client there too.
    [Parameter(ParameterSetName = 'Serve')]
    [ValidatePattern('^[a-fA-F0-9]{64}$')]
    [string]$SplitDiskFixtureHash,
    [Parameter(ParameterSetName = 'Serve')]
    [ValidateSet('cargo-live03','cargo-contact-v1','cargo-stage1-v2')]
    [string]$FixtureBuild = 'cargo-live03',
    [Parameter(ParameterSetName = 'Stop', Mandatory)]
    [switch]$Stop
)
$ErrorActionPreference = 'Stop'
if ($PSBoundParameters.ContainsKey('FixtureBuild') -and !$SplitDiskFixtureHash) {
    throw 'A selected fixture build requires its verified SHA-256.'
}
if (-not $IsWindows) { throw 'The local acceptance fixture requires Windows.' }
if ($RunId -match '^(CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9]|cargo|cargo-live03|cargo-contact-v1|cargo-stage1-v2|windows)$') {
    throw 'Reserved run name.'
}
$repo = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$base = Join-Path $env:LOCALAPPDATA 'EnvelopeAcceptance'
$run = Join-Path $base $RunId
$cluster = Join-Path $run 'cluster'
$ready = Join-Path $cluster 'ready.json'
$stopped = Join-Path $cluster 'stopped.json'

foreach ($path in @($base, $run, $cluster)) {
    if ((Test-Path -LiteralPath $path) -and
        ((Get-Item -Force -LiteralPath $path).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'Refusing a redirected lab directory.'
    }
}
if ($Stop) {
    $status = Get-Content -Raw -Encoding utf8 -LiteralPath $ready | ConvertFrom-Json
    if ($status.cluster_id -notmatch '^lab-[0-9]+-[0-9]+$' -or
        $status.cluster_id -ne $status.config.cluster_id) { throw 'Not a local acceptance fixture.' }
    $signal = Join-Path $cluster 'stop'
    if (-not (Test-Path -LiteralPath $stopped) -and -not (Test-Path -LiteralPath $signal)) {
        [IO.File]::Open($signal, [IO.FileMode]::CreateNew).Dispose()
    }
    $wait = [Diagnostics.Stopwatch]::StartNew()
    while (-not (Test-Path -LiteralPath $stopped)) {
        if ($wait.Elapsed.TotalSeconds -ge 60) { throw 'Final replica verification still outstanding.' }
        Start-Sleep -Milliseconds 250
    }
    $final = Get-Content -Raw -Encoding utf8 -LiteralPath $stopped | ConvertFrom-Json
    if ($final.cluster_id -ne $status.cluster_id -or $final.replicated_head -lt $status.replicated_head) {
        throw 'Unverified final replica state.'
    }
    Write-Output "Final replicated head $($final.replicated_head)"
    return
}

if (Test-Path -LiteralPath $run) { throw 'Use a new run ID. Existing credentials cannot be reused.' }
$cargo = (Get-Command cargo -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
$tools = Join-Path $repo 'target\tools'
# The prior fixture can still hold its test executable open. Never
# overwrite the running server when building its replacement.
$target = if ($RunId -eq 'live03') { 'cargo-live03' } else { 'cargo' }
$vars = @{
    CARGO_TARGET_DIR = Join-Path $base $target
    CARGO_BUILD_JOBS = if ($RunId -eq 'live03') { '2' } else { '4' }
    CARGO_PROFILE_RELEASE_OPT_LEVEL = '2'
    ETCD_BIN = Join-Path $tools 'etcd-v3.6.14-windows-amd64\etcd.exe'
    PROTOC = Join-Path $tools 'protoc\bin\protoc.exe'
    ENVELOPE_FIXTURE_DIR = $cluster
    ENVELOPE_FIXTURE_S1_URL = 'https://127.0.0.1:38443/'
    ENVELOPE_FIXTURE_S2_URL = 'https://127.0.0.1:38444/'
}
$privateRoots = @($run)
$splitClient = $RunId -in @('live05','live06','live07','live08','live09','live90')
if ($splitClient) {
    if (!$SplitDiskFixtureHash) { throw "$RunId requires the pinned split-disk fixture." }
    if ($RunId -in @('live06','live07','live08','live09','live90') -and ($RunId -cnotin @('live06','live07','live08','live09','live90') -or [IO.Path]::GetPathRoot($repo) -ne 'D:\')) {
        throw 'This run requires its exact run ID on the D: lab volume.'
    }
    $privateParent = Join-Path $repo '.local-secrets'
    $client = Join-Path $privateParent "windows-$RunId"
    if ((Test-Path -LiteralPath $client) -or
        ((Get-Item -Force -LiteralPath $privateParent).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'Use a fresh, non-redirected lab client directory.'
    }
    $privateRoots += $client
}
if ($SplitDiskFixtureHash) {
    $dataParent = Join-Path $repo 'target'
    $data = Join-Path $dataParent "private-acceptance-$RunId"
    if ((Test-Path -LiteralPath $data) -or
        ((Get-Item -LiteralPath $dataParent).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'Use a fresh data directory on the repo volume.'
    }
    $hostDisk = Get-Partition -DriveLetter ([IO.Path]::GetPathRoot($base)[0])
    $dataDisk = Get-Partition -DriveLetter ([IO.Path]::GetPathRoot($data)[0])
    if ($null -eq $hostDisk -or $null -eq $dataDisk -or $hostDisk.DiskNumber -eq $dataDisk.DiskNumber) {
        throw 'Fixture and desktop data require separate disks.'
    }
    $deps = $base
    foreach ($part in @($FixtureBuild, 'release', 'deps')) {
        $deps = Join-Path $deps $part
        if ((Get-Item -LiteralPath $deps).Attributes -band [IO.FileAttributes]::ReparsePoint) {
            throw 'Cannot use a redirected acceptance fixture.'
        }
    }
    $matchesByHash = @(Get-ChildItem -LiteralPath $deps -File -Filter 'ha_runtime-*.exe' |
        Where-Object { $_.Name -match '^ha_runtime-[a-f0-9]+\.exe$' -and
            -not ($_.Attributes -band [IO.FileAttributes]::ReparsePoint) -and
            (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash -eq $SplitDiskFixtureHash })
    if ($matchesByHash.Count -ne 1) { throw 'Cannot identify the pinned server test build.' }
    $fixture = $matchesByHash[0].FullName
    $vars.CARGO_TARGET_DIR = $data
    $privateRoots += $data
}
foreach ($file in @($vars.ETCD_BIN, $vars.PROTOC, (Join-Path $repo 'Cargo.lock'),
                    (Join-Path $repo 'apps\envelope-server\tests\support\acceptance_fixture.rs'))) {
    if (-not (Test-Path -LiteralPath $file -PathType Leaf)) { throw "Missing fixture dependency $file" }
}
if ($CheckOnly) {
    Write-Output "Run path and local executables checked for $RunId. No cluster started."
    return
}

# Restrict the run directory at creation, before any lab secrets are written.
[void][IO.Directory]::CreateDirectory($base)
$acl = [System.Security.AccessControl.DirectorySecurity]::new()
$acl.SetAccessRuleProtection($true, $false)
$principals = @(
    [System.Security.Principal.WindowsIdentity]::GetCurrent().User
    [System.Security.Principal.SecurityIdentifier]::new('S-1-5-18')
    [System.Security.Principal.SecurityIdentifier]::new('S-1-5-32-544')
)
foreach ($principal in $principals) {
    $acl.AddAccessRule([System.Security.AccessControl.FileSystemAccessRule]::new(
        $principal, 'FullControl', 'ContainerInherit,ObjectInherit', 'None', 'Allow'))
}
foreach ($privateRoot in $privateRoots) {
    if (Test-Path -LiteralPath $privateRoot) { throw 'Private directory already exists.' }
    [System.IO.FileSystemAclExtensions]::Create([IO.DirectoryInfo]::new($privateRoot), $acl)
    $actual = Get-Acl -LiteralPath $privateRoot
    if (-not $actual.AreAccessRulesProtected -or
        $actual.GetSecurityDescriptorSddlForm('Access') -ne $acl.GetSecurityDescriptorSddlForm('Access')) {
        throw 'Cannot verify the private run directory permissions.'
    }
}

if ($splitClient) {
    $binding = [guid]::NewGuid().ToString('N')
    foreach ($location in @($run,$client)) {
        $stream = [IO.File]::Open((Join-Path $location 'client.binding'), [IO.FileMode]::CreateNew)
        try {
            $stream.Write([Text.Encoding]::ASCII.GetBytes($binding), 0, $binding.Length)
            $stream.Flush($true)
        } finally {
            $stream.Dispose()
        }
    }
}
$previous = @{}
Push-Location -LiteralPath $repo
try {
    foreach ($name in $vars.Keys) {
        $previous[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
        [Environment]::SetEnvironmentVariable($name, $vars[$name], 'Process')
    }
    Write-Output "Waiting for fixture lifecycle. Check readiness at $ready"
    if ($SplitDiskFixtureHash) {
        if ((Get-FileHash -LiteralPath $fixture).Hash -ne $SplitDiskFixtureHash) { throw 'Fixture changed.' }
        & $fixture acceptance_fixture::serve --ignored --exact
    } else {
        & $cargo test --locked --offline -p envelope-server --test ha_runtime --release acceptance_fixture::serve -- --ignored --exact
    }
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $stopped -PathType Leaf)) {
        throw 'Fixture did not finish with a verified shutdown.'
    }
} finally {
    foreach ($name in $previous.Keys) {
        [Environment]::SetEnvironmentVariable($name, $previous[$name], 'Process')
    }
    Pop-Location
}
