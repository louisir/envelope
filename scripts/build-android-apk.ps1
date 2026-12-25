param(
    [string]$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path,
    [ValidateSet("debug", "release")]
    [string]$Mode = "debug",
    [ValidateSet("android-arm64", "android-x64")]
    [string]$TargetPlatform = "android-arm64",
    [string]$ProxyHost = "127.0.0.1",
    [string]$ProxyPort = "10808",
    [string]$AppVersion = "",
    [string]$BuildName = "",
    [int]$BuildNumber = 0,
    [object]$BuildMetadata = $null,
    [string]$UpdateChannel = "stable",
    [string]$UpdateBaseUrl = "",
    [switch]$NoProxy,
    [switch]$SkipFfiBuild,
    [switch]$SkipReleaseSigningInit,
    [switch]$SkipUpdateManifest,
    [switch]$EnableAdbBridge,
    [string]$FlutterSdkRoot = $env:FLUTTER_ROOT
)

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path -LiteralPath $RepoRoot).Path
$TargetPlatform = $TargetPlatform.ToLowerInvariant()
$nativeAbi = if ($TargetPlatform -eq 'android-x64') { 'x86_64' } else { 'arm64-v8a' }

. (Join-Path $PSScriptRoot "client-build-version.ps1")

$projectFlutter = Join-Path $RepoRoot '.build\toolchains\flutter'
if (-not $FlutterSdkRoot -and (Test-Path -LiteralPath (Join-Path $projectFlutter 'bin\flutter.bat') -PathType Leaf)) {
    $FlutterSdkRoot = $projectFlutter
}
if ($FlutterSdkRoot) {
    $FlutterSdkRoot = (Resolve-Path -LiteralPath $FlutterSdkRoot).Path
    $flutterCommand = Join-Path $FlutterSdkRoot 'bin\flutter.bat'
    if (-not (Test-Path -LiteralPath $flutterCommand -PathType Leaf)) {
        throw "Flutter SDK does not contain bin\flutter.bat: $FlutterSdkRoot"
    }
} else {
    $flutterCommand = (Get-Command flutter -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty Source)
    if (-not $flutterCommand) {
        $flutterCommand = (Resolve-Path -LiteralPath (Join-Path $env:USERPROFILE 'scoop\apps\flutter\current\bin\flutter.bat')).Path
    }
}

$versionMetadata = Resolve-ClientBuildVersion `
    -RepoRoot $RepoRoot `
    -Platform Android `
    -AppVersion $AppVersion `
    -BuildMetadata $BuildMetadata
$AppVersion = $versionMetadata.AppVersion
if (-not [string]::IsNullOrWhiteSpace($BuildName) -and $BuildName -ne $AppVersion) {
    throw "Android BuildName must equal the complete AppVersion: $AppVersion"
}
if ($BuildNumber -ne 0 -and $BuildNumber -ne $versionMetadata.AndroidVersionCode) {
    throw "Android BuildNumber must equal the reserved versionCode: $($versionMetadata.AndroidVersionCode)"
}
$BuildName = $AppVersion
$BuildNumber = [int]$versionMetadata.AndroidVersionCode

function Add-PathIfExists {
    param([string]$Path)

    if ($Path -and (Test-Path -LiteralPath $Path)) {
        $env:Path = "$Path;$env:Path"
    }
}

function Invoke-ManifestScript {
    param(
        [Parameter(Mandatory = $true)]
        [string]$ScriptPath,
        [Parameter(Mandatory = $true)]
        [AllowEmptyString()]
        [string[]]$Arguments
    )

    if ($PSVersionTable.PSVersion.Major -lt 7) {
        $pwsh = Get-Command pwsh -ErrorAction SilentlyContinue
        if ($pwsh) {
            & $pwsh.Source -NoProfile -ExecutionPolicy Bypass -File $ScriptPath @Arguments
            if ($LASTEXITCODE -ne 0) {
                throw "$ScriptPath failed with exit code $LASTEXITCODE"
            }
            return
        }
    }

    if ($Arguments.Count % 2 -ne 0) {
        throw "Manifest script arguments must be -Name value pairs: $($Arguments -join ' ')"
    }
    $scriptArguments = @{}
    for ($i = 0; $i -lt $Arguments.Count; $i += 2) {
        $name = $Arguments[$i]
        if (-not $name.StartsWith("-", [System.StringComparison]::Ordinal)) {
            throw "Manifest script argument name must start with '-': $name"
        }
        $scriptArguments[$name.TrimStart("-")] = $Arguments[$i + 1]
    }
    & $ScriptPath @scriptArguments
}

$appRoot = Join-Path $RepoRoot "apps\envelope_app"

function Invoke-AndroidApkBuild {
    if ($FlutterSdkRoot) {
        $env:FLUTTER_ROOT = $FlutterSdkRoot
        Add-PathIfExists (Join-Path $FlutterSdkRoot 'bin')
    }
    Add-PathIfExists (Join-Path $env:USERPROFILE "scoop\persist\rustup\.cargo\bin")
    Add-PathIfExists (Join-Path $env:USERPROFILE ".cargo\bin")

    if (-not $NoProxy) {
        $proxyArgs = "-Dhttp.proxyHost=$ProxyHost -Dhttp.proxyPort=$ProxyPort -Dhttps.proxyHost=$ProxyHost -Dhttps.proxyPort=$ProxyPort"
        $env:JAVA_OPTS = (($env:JAVA_OPTS, $proxyArgs) -join " ").Trim()
        $env:GRADLE_OPTS = (($env:GRADLE_OPTS, $proxyArgs) -join " ").Trim()
        $env:HTTP_PROXY = "http://$ProxyHost`:$ProxyPort"
        $env:HTTPS_PROXY = "http://$ProxyHost`:$ProxyPort"
    }

    if (-not $SkipFfiBuild) {
        & (Join-Path $RepoRoot "scripts\build-android-ffi.ps1") -RepoRoot $RepoRoot -Abi $nativeAbi
        if ($LASTEXITCODE -ne 0) {
            throw "Android FFI build failed with exit code $LASTEXITCODE"
        }
    }

    $nativeLibrary = Join-Path $appRoot "android\app\src\main\jniLibs\$nativeAbi\libenvelope_ffi.so"
    if (-not (Test-Path -LiteralPath $nativeLibrary -PathType Leaf) -or (Get-Item -LiteralPath $nativeLibrary).Length -eq 0) {
        throw "Missing Android $nativeAbi native library: $nativeLibrary"
    }

    if ($Mode -eq "release" -and -not $SkipReleaseSigningInit) {
        & (Join-Path $RepoRoot "scripts\init-android-release-signing.ps1") -RepoRoot $RepoRoot
    }

    $manualSource = Join-Path $RepoRoot "docs\android-user-manual.html"
    $manualAsset = Join-Path $appRoot "assets\manual\android-user-manual.html"
    if (-not (Test-Path -LiteralPath $manualSource)) {
        throw "Android user manual source not found: $manualSource"
    }
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $manualAsset) | Out-Null
    Copy-Item -LiteralPath $manualSource -Destination $manualAsset -Force

    Push-Location $appRoot
    try {
        $buildArgs = @(
            "build",
            "apk",
            "--$Mode",
            "--target-platform",
            $TargetPlatform,
            "--build-name",
            $BuildName,
            "--build-number",
            $BuildNumber.ToString(),
            "--dart-define=ENVELOPE_APP_VERSION=$AppVersion"
        )
        if ($EnableAdbBridge) {
            $buildArgs += "--dart-define=ENVELOPE_ADB_BRIDGE=true"
        }
        & $flutterCommand @buildArgs
        if ($LASTEXITCODE -ne 0) {
            throw "Flutter Android $Mode build failed with exit code $LASTEXITCODE"
        }
    }
    finally {
        Pop-Location
    }
}

# The paired build invokes Windows packaging in this same PowerShell process.
$originalEnvironment = @{}
foreach ($name in 'Path', 'FLUTTER_ROOT', 'JAVA_OPTS', 'GRADLE_OPTS', 'HTTP_PROXY', 'HTTPS_PROXY') {
    $originalEnvironment[$name] = [Environment]::GetEnvironmentVariable($name)
}
try {
    Invoke-AndroidApkBuild
}
finally {
    foreach ($entry in $originalEnvironment.GetEnumerator()) {
        if ($null -eq $entry.Value) {
            [Environment]::SetEnvironmentVariable($entry.Key, [Management.Automation.Language.NullString]::Value)
        } else {
            [Environment]::SetEnvironmentVariable($entry.Key, $entry.Value)
        }
    }
}

$apkDir = Join-Path $appRoot "build\app\outputs\flutter-apk"
$defaultApk = Join-Path $apkDir "app-$Mode.apk"
if (-not (Test-Path -LiteralPath $defaultApk -PathType Leaf) -or (Get-Item -LiteralPath $defaultApk).Length -eq 0) {
    throw "Flutter finished without the expected APK: $defaultApk"
} else {
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $apk = [System.IO.Compression.ZipFile]::OpenRead($defaultApk)
    try {
        $nativeEntries = @($apk.Entries | Where-Object FullName -clike 'lib/*/*.so')
        foreach ($name in 'libenvelope_ffi.so', 'libflutter.so', 'libsqlcipher.so') {
            $entry = @($nativeEntries | Where-Object FullName -ceq "lib/$nativeAbi/$name")
            if ($entry.Count -ne 1 -or $entry[0].Length -eq 0) {
                throw "APK must contain exactly one non-empty $nativeAbi/$name file: $defaultApk"
            }
        }
        if ($nativeEntries | Where-Object FullName -cnotlike "lib/$nativeAbi/*") {
            throw "Unexpected native ABI in $TargetPlatform APK: $defaultApk"
        }
    }
    finally {
        $apk.Dispose()
    }
    $safeVersion = $AppVersion -replace '[^A-Za-z0-9._-]', '_'
    $suffix = if ($nativeAbi -eq 'x86_64') { '-x86_64' } else { '' }
    $versionedApk = Join-Path $apkDir "envelope-$safeVersion$($suffix)-$Mode.apk"
    Copy-Item -LiteralPath $defaultApk -Destination $versionedApk -Force
    Write-Host "App version: $AppVersion"
    Write-Host "Android build name: $BuildName"
    Write-Host "Android build number: $BuildNumber"
    Write-Host "Versioned APK: $versionedApk"
    if ($Mode -eq "release" -and -not $SkipUpdateManifest) {
        $writeManifestArgs = @(
            "-RepoRoot", $RepoRoot,
            "-ApkPath", $versionedApk,
            "-AppVersion", $AppVersion,
            "-VersionCode", $BuildNumber.ToString(),
            "-Channel", $UpdateChannel
        )
        if (-not [string]::IsNullOrWhiteSpace($UpdateBaseUrl)) {
            $writeManifestArgs += @("-BaseUrl", $UpdateBaseUrl)
        }
        Invoke-ManifestScript `
            -ScriptPath (Join-Path $RepoRoot "scripts\write-android-update-manifest.ps1") `
            -Arguments $writeManifestArgs
        $manifestPath = [IO.Path]::ChangeExtension($versionedApk, ".update.json")
        Invoke-ManifestScript `
            -ScriptPath (Join-Path $RepoRoot "scripts\verify-android-update-manifest.ps1") `
            -Arguments @(
                "-RepoRoot", $RepoRoot,
                "-ManifestPath", $manifestPath,
                "-ApkPath", $versionedApk
            )
    }
}
