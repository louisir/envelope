# Offline checks of the APK build wrapper. Use a stub SDK and a test-only
# repository so that no production counter, key or installed SDK is accessed.
[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$root = Join-Path $PSScriptRoot ("..\target\android-build-test-" + [guid]::NewGuid().ToString('N'))
$wrapper = Join-Path $PSScriptRoot 'build-android-apk.ps1'
$app = Join-Path $root 'apps\envelope_app'
$native = Join-Path $app 'android\app\src\main\jniLibs\arm64-v8a'
$apkDir = Join-Path $app 'build\app\outputs\flutter-apk'
$sdk = Join-Path $root '.build\toolchains\flutter'
$bin = Join-Path $sdk 'bin'
$docs = Join-Path $root 'docs'
New-Item -ItemType Directory -Path $native, $apkDir, $bin, $docs -Force | Out-Null
Set-Content -LiteralPath (Join-Path $docs 'android-user-manual.html') -Value 'test'
$flutter = Join-Path $bin 'flutter.bat'
Set-Content -LiteralPath $flutter -Encoding ascii -Value '@exit /b 7'
$arguments = @{ RepoRoot = $root; SkipFfiBuild = $true; FlutterSdkRoot = $sdk }
$original = @{}
foreach ($name in 'Path', 'JAVA_OPTS', 'GRADLE_OPTS', 'HTTP_PROXY', 'HTTPS_PROXY', 'FLUTTER_ROOT') {
    $original[$name] = [Environment]::GetEnvironmentVariable($name)
}
$location = (Get-Location).Path

function Assert-BuildEnvironment {
    if ($location -cne (Get-Location).Path) { throw 'Changed working directory' }
    foreach ($name in $original.Keys) {
        if (-not [object]::Equals($original[$name], [Environment]::GetEnvironmentVariable($name))) {
            throw "Build leaked environment variable $name"
        }
    }
}

function Assert-RejectedBuild([string]$reason) {
    try { & $wrapper @arguments }
    catch {
        if ($_.Exception.Message -notlike "*$reason*") { throw }
        Assert-BuildEnvironment
        return
    }
    throw "Test build failed to reject $reason"
}

Assert-RejectedBuild 'Missing Android arm64-v8a native library'
Set-Content -LiteralPath (Join-Path $native 'libenvelope_ffi.so') -Value 'fixture'
Assert-RejectedBuild 'exit code 7'
Set-Content -LiteralPath $flutter -Encoding ascii -Value @'
@echo off
if not "%1 %2 %3"=="build apk --debug" exit /b 9
if not "%FLUTTER_ROOT%\bin\flutter.bat"=="%~f0" exit /b 10
echo %* > flutter-args.txt
exit /b 0
'@
Add-Type -AssemblyName System.IO.Compression.FileSystem
$apk = Join-Path $apkDir 'app-debug.apk'
$archive = [IO.Compression.ZipFile]::Open($apk, [IO.Compression.ZipArchiveMode]::Create)
$archive.Dispose()
Assert-RejectedBuild 'APK must contain exactly one'
$archive = [IO.Compression.ZipFile]::Open($apk, [IO.Compression.ZipArchiveMode]::Update)
try {
    foreach ($name in 'libenvelope_ffi.so', 'libflutter.so', 'libsqlcipher.so') {
        $stream = $archive.CreateEntry("lib/arm64-v8a/$name").Open()
        try { $stream.WriteByte(1) } finally { $stream.Dispose() }
    }
} finally { $archive.Dispose() }
$arguments.FlutterSdkRoot = ''
& $wrapper @arguments
Assert-BuildEnvironment
if ((Get-Content (Join-Path $app 'flutter-args.txt') -Raw) -match 'skip-build-dependency-validation') {
    throw 'Dependency validation was skipped'
}
if (@(Get-ChildItem $apkDir -Filter 'envelope-*-debug.apk').Count -ne 1) { throw 'Unexpected APK outputs' }
$arguments.TargetPlatform = 'android-x64'
Assert-RejectedBuild 'Missing Android x86_64 native library'
$x64 = Join-Path $app 'android\app\src\main\jniLibs\x86_64'
New-Item -ItemType Directory -Path $x64 -Force | Out-Null
Set-Content -LiteralPath (Join-Path $x64 'libenvelope_ffi.so') -Value 'fixture'
Assert-RejectedBuild 'non-empty x86_64/libenvelope_ffi.so'
Write-Host '[PASS] SDK selection, environment restoration, missing native library, failed build, invalid package, and versioned APK output.'
