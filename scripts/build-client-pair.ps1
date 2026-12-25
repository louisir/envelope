[CmdletBinding()]
param(
    [string]$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path,
    [string]$AppVersion = '',
    [string]$BuildName = '',
    [ValidateSet('debug', 'release')]
    [string]$AndroidMode = 'release',
    [switch]$SkipAndroidFfiBuild,
    [switch]$SkipAndroidUpdateManifest,
    [switch]$WindowsFrameworkDependent,
    [switch]$SkipWindowsVerification,
    [string]$FlutterSdkRoot = $env:FLUTTER_ROOT
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

& (Join-Path $RepoRoot 'scripts\verify-client-parity.ps1') -RepoRoot $RepoRoot

. (Join-Path $PSScriptRoot 'client-build-version.ps1')
if ($AppVersion -or $BuildName) { throw 'Paired builds allocate separate platform counts automatically; use standalone scripts for explicit version overrides.' }
$buildTimestamp = Get-ClientBuildTimestamp
$androidMetadata = Resolve-ClientBuildVersion -RepoRoot $RepoRoot -Platform Android -BuildTimestamp $buildTimestamp
$windowsMetadata = Resolve-ClientBuildVersion -RepoRoot $RepoRoot -Platform Windows -BuildTimestamp $buildTimestamp

$androidArguments = @{
    RepoRoot = $RepoRoot
    Mode = $AndroidMode
    BuildMetadata = $androidMetadata
    FlutterSdkRoot = $FlutterSdkRoot
}
if ($SkipAndroidFfiBuild) {
    $androidArguments.SkipFfiBuild = $true
}
if ($SkipAndroidUpdateManifest) {
    $androidArguments.SkipUpdateManifest = $true
}
& (Join-Path $RepoRoot 'scripts\build-android-apk.ps1') @androidArguments

$windowsArguments = @{
    BuildMetadata = $windowsMetadata
}
if (-not $WindowsFrameworkDependent) {
    $windowsArguments.SelfContained = $true
}
if ($SkipWindowsVerification) {
    $windowsArguments.SkipVerification = $true
}
& (Join-Path $RepoRoot 'scripts\build-windows-wpf.ps1') @windowsArguments

Write-Host "[PASS] Android $($androidMetadata.AppVersion) / Windows $($windowsMetadata.AppVersion), build timestamp $buildTimestamp."
