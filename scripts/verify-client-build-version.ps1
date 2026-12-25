[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$helper = Join-Path $PSScriptRoot 'client-build-version.ps1'
. $helper
$testRoot = Join-Path (Join-Path $PSScriptRoot '..\target') ("version-verification-$([Guid]::NewGuid().ToString('N'))")
$stamp = Get-ClientBuildTimestamp
$first = Resolve-ClientBuildVersion -RepoRoot $testRoot -Platform Windows -BuildTimestamp $stamp
$android = Resolve-ClientBuildVersion -RepoRoot $testRoot -Platform Android -BuildTimestamp $stamp
$secondAndroid = Resolve-ClientBuildVersion -RepoRoot $testRoot -Platform Android
if ($first.BuildTimes -ne 13 -or $android.BuildTimes -ne 113 -or $secondAndroid.BuildTimes -ne 114 -or
    $first.AppVersion -notmatch '^0\.13\.\d{6}\.\d{6}\.\d{3}$' -or
    $first.BuildTimestamp -cne $android.BuildTimestamp -or
    $secondAndroid.AndroidVersionCode -le $android.AndroidVersionCode) { throw 'Platform seed/sequential version reservation failed.' }
$same = Resolve-ClientBuildVersion -RepoRoot $testRoot -Platform Windows -BuildMetadata $first
if ($same.AppVersion -cne $first.AppVersion -or
    (Get-Content (Join-Path $testRoot '.build\client-version.json') -Raw | ConvertFrom-Json).windows.build_times -ne 13) {
    throw 'Pair metadata reuse allocated another build count.'
}
$jobs = @(1..4 | ForEach-Object {
    Start-Job -ScriptBlock { param($helperPath, $root); . $helperPath; Resolve-ClientBuildVersion -RepoRoot $root -Platform Windows } -ArgumentList $helper, $testRoot
})
try {
    $results = @($jobs | Wait-Job | Receive-Job -ErrorAction Stop)
    if (($results.BuildTimes | Sort-Object) -join ',' -ne '14,15,16,17') { throw 'Concurrent builds reused or lost a count.' }
} finally { $jobs | Remove-Job -Force }
foreach ($invalid in @('v1.0.1.20261009120000.000', '0.18.261332.120000.000', '0.99.261009.120000.000')) {
    $rejected = $false
    try { Resolve-ClientBuildVersion -RepoRoot $testRoot -Platform Windows -AppVersion $invalid | Out-Null }
    catch { $rejected = $true }
    if (-not $rejected) { throw "Accepted invalid version: $invalid" }
}
$large = New-ClientBuildMetadata -Platform Windows -AppVersion '0.65535.261009.120000.001'
if ($large.WindowsVersion -cne '0.1.0') { throw 'Windows numeric version rollover failed.' }
$maximum = New-ClientBuildMetadata -Platform Windows -AppVersion '0.2100000000.261009.120000.001'
if ($maximum.WindowsVersion.Split('.') | Where-Object { [int]$_ -gt 65534 }) { throw 'Windows numeric version component overflow.' }
$statePath = Join-Path $testRoot '.build\client-version.json'
$state = Get-Content $statePath -Raw | ConvertFrom-Json
if ($state.windows.build_times -ne 17 -or $state.android.build_times -ne 114) { throw 'Reservations changed the wrong platform count.' }
$snapshot = [IO.File]::ReadAllText($statePath)
foreach ($invalidState in 'rolled_back', 'missing_upgrade_code') {
    $testState = $snapshot | ConvertFrom-Json
    if ($invalidState -eq 'rolled_back') { $testState.windows.build_times = 16 }
    else { $testState.android.android_version_code = 0 }
    $damaged = $testState | ConvertTo-Json -Depth 4
    [IO.File]::WriteAllText($statePath, $damaged)
    $rejected = $false
    try { Resolve-ClientBuildVersion -RepoRoot $testRoot -Platform Windows | Out-Null } catch { $rejected = $true }
    if (-not $rejected -or [IO.File]::ReadAllText($statePath) -cne $damaged) { throw "Invalid state accepted or changed: $invalidState" }
}
[IO.File]::WriteAllText($statePath, '{broken state')
$rejected = $false
try { Resolve-ClientBuildVersion -RepoRoot $testRoot -Platform Windows | Out-Null } catch { $rejected = $true }
if (-not $rejected) { throw 'Corrupt state silently reset the build count.' }
Write-Host '[PASS] Windows 13 / Android 113 seeds, independent counters, shared timestamps, monotonic Android codes, metadata reuse, concurrent reservations, invalid dates/counts, numeric rollover, and corrupt-state rejection.'
