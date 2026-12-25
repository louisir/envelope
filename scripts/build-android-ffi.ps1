param(
    [string]$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path,
    [ValidateSet("aarch64-linux-android", "x86_64-linux-android")]
    [string]$AndroidTarget = "aarch64-linux-android",
    [ValidateSet("arm64-v8a", "x86_64")]
    [string]$Abi = "arm64-v8a"
)

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path -LiteralPath $RepoRoot).Path
if (-not $PSBoundParameters.ContainsKey('Abi') -and $AndroidTarget -eq 'x86_64-linux-android') {
    $Abi = 'x86_64'
}
if (-not $PSBoundParameters.ContainsKey('AndroidTarget') -and $Abi -eq 'x86_64') {
    $AndroidTarget = 'x86_64-linux-android'
}
if (($Abi -eq 'x86_64') -ne ($AndroidTarget -eq 'x86_64-linux-android')) {
    throw "Android target $AndroidTarget does not match ABI $Abi"
}

function Add-PathIfExists {
    param([string]$Path)

    if ($Path -and (Test-Path -LiteralPath $Path)) {
        $env:Path = "$Path;$env:Path"
    }
}

function Find-AndroidNdkBin {
    $candidateRoots = @()

    if ($env:ANDROID_NDK_HOME) {
        $candidateRoots += $env:ANDROID_NDK_HOME
    }
    if ($env:ANDROID_NDK_ROOT) {
        $candidateRoots += $env:ANDROID_NDK_ROOT
    }
    if ($env:ANDROID_HOME) {
        $candidateRoots += (Join-Path $env:ANDROID_HOME "ndk")
    }
    if ($env:ANDROID_SDK_ROOT) {
        $candidateRoots += (Join-Path $env:ANDROID_SDK_ROOT "ndk")
    }

    $defaultSdk = Join-Path $env:LOCALAPPDATA "Android\Sdk\ndk"
    $candidateRoots += $defaultSdk

    foreach ($root in $candidateRoots | Select-Object -Unique) {
        if (-not (Test-Path -LiteralPath $root)) {
            continue
        }

        if (Test-Path -LiteralPath (Join-Path $root "toolchains\llvm\prebuilt\windows-x86_64\bin")) {
            return (Join-Path $root "toolchains\llvm\prebuilt\windows-x86_64\bin")
        }

        $versioned = Get-ChildItem -LiteralPath $root -Directory -ErrorAction SilentlyContinue |
            Sort-Object Name -Descending

        foreach ($dir in $versioned) {
            $bin = Join-Path $dir.FullName "toolchains\llvm\prebuilt\windows-x86_64\bin"
            if (Test-Path -LiteralPath $bin) {
                return $bin
            }
        }
    }

    throw "Android NDK not found. Install it with Android Studio SDK Manager, or set ANDROID_NDK_HOME."
}

$previousPath = $env:Path
$ndkBin = Find-AndroidNdkBin
Push-Location $RepoRoot
try {
    Add-PathIfExists (Join-Path $env:USERPROFILE "scoop\apps\rustup\current\.cargo\bin")
    Add-PathIfExists (Join-Path $env:USERPROFILE ".cargo\bin")
    Add-PathIfExists $ndkBin

    $destDir = Join-Path $RepoRoot "apps\envelope_app\android\app\src\main\jniLibs\$Abi"
    $source = Join-Path $RepoRoot "target\$AndroidTarget\release\libenvelope_ffi.so"
    $dest = Join-Path $destDir "libenvelope_ffi.so"

    rustup target add $AndroidTarget
    if ($LASTEXITCODE -ne 0) { throw "Failed to install Rust Android target: $LASTEXITCODE" }
    cargo build -p envelope-ffi --target $AndroidTarget --release --locked
    if ($LASTEXITCODE -ne 0) { throw "Android native build failed: $LASTEXITCODE; refusing to copy an older library." }

    if (-not (Test-Path -LiteralPath $source)) {
        throw "Rust build completed, but $source was not created."
    }

    New-Item -ItemType Directory -Path $destDir -Force | Out-Null
    Copy-Item -LiteralPath $source -Destination $dest -Force

    Write-Host "Android FFI library copied to $dest"
}
finally {
    $env:Path = $previousPath
    Pop-Location
}
