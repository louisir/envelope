#Requires -Version 7.0
# Build only. Never launch, install, unlock, reset or inspect any device.
[CmdletBinding()]
param(
    [ValidateSet('profile','debug')]
    [string]$Mode = 'profile',
    [string]$JavaHome = 'C:\Program Files\Android\Android Studio\jbr',
    [string]$AndroidSdk = "$env:LOCALAPPDATA\Android\sdk",
    [switch]$Offline,
    [switch]$SecondLab,
    [switch]$ThirdLab,
    [switch]$FourthLab,
    [switch]$FifthLab,
    [switch]$SixthLab,
    [switch]$SeventhLab,
    [switch]$EighthLab,
    [switch]$NinthLab,
    [ValidateRange(1,3)]
    [int]$MaxWorkers = 3
)

$ErrorActionPreference = 'Stop'
if (@($SecondLab, $ThirdLab, $FourthLab, $FifthLab, $SixthLab, $SeventhLab, $EighthLab, $NinthLab).Where({ $_.IsPresent }).Count -gt 1) {
    throw 'Lab selectors are mutually exclusive'
}
$app = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$flutter = (Resolve-Path -LiteralPath (Join-Path $app '..\..\.build\toolchains\flutter')).Path
$buildTools = Join-Path $AndroidSdk 'build-tools\36.1.0'
$native = Join-Path $app 'android\app\src\main\jniLibs\arm64-v8a\libenvelope_ffi.so'
foreach ($path in @($native, "$JavaHome\bin\java.exe", "$flutter\bin\flutter.bat",
                   "$buildTools\aapt.exe", "$buildTools\apksigner.bat")) {
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw "Missing $path" }
}
$before = @{}
foreach ($name in @('Path','JAVA_HOME','FLUTTER_ROOT','CI','FLUTTER_SUPPRESS_ANALYTICS')) {
    $before[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
}
$gitDir = Split-Path -Parent (Get-Command git.exe).Source
$output = New-Item -ItemType Directory -Force -Path "$app\build\private-lab"
$define = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes('ENVELOPE_PRIVATE_LAB=true'))
$package = 'com.iamlouis.envelope.lab'
if ($SecondLab) {
    $package += '2'
    $define += ',' + [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes('ENVELOPE_SECOND_LAB=true'))
} elseif ($ThirdLab) {
    $package += '3'
    $define += ',' + [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes('ENVELOPE_THIRD_LAB=true'))
} elseif ($FourthLab) {
    $package += '4'
    $define += ',' + [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes('ENVELOPE_FOURTH_LAB=true'))
} elseif ($FifthLab) {
    $package += '5'
    $define += ',' + [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes('ENVELOPE_FIFTH_LAB=true'))
} elseif ($SixthLab) {
    $package += '6'
    $define += ',' + [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes('ENVELOPE_SIXTH_LAB=true'))
} elseif ($SeventhLab) {
    $package += '7'
    $define += ',' + [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes('ENVELOPE_SEVENTH_LAB=true'))
} elseif ($EighthLab) {
    $package += '8'
    $define += ',' + [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes('ENVELOPE_EIGHTH_LAB=true'))
} elseif ($NinthLab) {
    $package += '9'
    $define += ',' + [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes('ENVELOPE_NINTH_LAB=true'))
}
$task = if ($Mode -eq 'profile') { ':app:assembleProfile' } else { ':app:assembleDebug' }
$options = @('--console=plain',"--max-workers=$MaxWorkers",'-Ptarget-platform=android-arm64',"-Pdart-defines=$define")
if ($Offline) { $options += '--offline' }
Push-Location -LiteralPath "$app\android"
try {
    $env:JAVA_HOME = $JavaHome
    $env:FLUTTER_ROOT = $flutter
    $env:CI = 'true'
    $env:FLUTTER_SUPPRESS_ANALYTICS = 'true'
    $env:Path = "$JavaHome\bin;$flutter\bin;$flutter\bin\cache\dart-sdk\bin;$env:SystemRoot\System32;$env:SystemRoot;$gitDir;$PSHOME"
    & .\gradlew.bat @options $task
    if ($LASTEXITCODE -ne 0) { throw "Lab $Mode compilation failed" }
    $apk = "$app\build\app\outputs\flutter-apk\app-$Mode.apk"
    & "$buildTools\apksigner.bat" verify --verbose $apk
    if ($LASTEXITCODE -ne 0) { throw 'Invalid APK signature' }
    $badging = & "$buildTools\aapt.exe" dump badging $apk
    if ($LASTEXITCODE -ne 0 -or
        -not ($badging -match "^package: name='$([regex]::Escape($package))' ") -or
        -not ($badging -match "^native-code: 'arm64-v8a'\s*$") -or
        -not ($badging -match '^application-debuggable')) {
        throw 'Expected a separate ARM64 lab package with run-as access'
    }
    $zip = [IO.Compression.ZipFile]::OpenRead($apk)
    try {
        foreach ($name in @('libenvelope_ffi.so','libsqlcipher.so','libflutter.so')) {
            if ($null -eq $zip.GetEntry("lib/arm64-v8a/$name")) { throw "Missing $name" }
        }
        if ($Mode -eq 'profile' -and $null -eq $zip.GetEntry('lib/arm64-v8a/libapp.so')) {
            throw 'Expected AOT libapp.so'
        }
    } finally {
        $zip.Dispose()
    }
    $sha = (Get-FileHash -LiteralPath $apk -Algorithm SHA256).Hash
    $file = Join-Path $output.FullName "envelope-lab-$Mode-$sha.apk"
    if (-not (Test-Path -LiteralPath $file)) { Copy-Item -LiteralPath $apk -Destination $file }
    if ((Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash -ne $sha) {
        throw 'Lab artifact hash mismatch'
    }
    [pscustomobject]@{Path=$file; SHA256=$sha; Mode=$Mode; Package=$package}
} finally {
    Pop-Location
    foreach ($entry in $before.GetEnumerator()) {
        [Environment]::SetEnvironmentVariable($entry.Key,$entry.Value,'Process')
    }
}
