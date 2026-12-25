[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

function Assert-ManifestFailure {
    param([scriptblock]$Action, [string]$Expected)
    try { & $Action } catch {
        if ($_.Exception.Message -notlike "*$Expected*") { throw }
        return
    }
    throw "Expected failure containing '$Expected'"
}

# Keep fixture signing material outside the project and its signing directory.
$tempRoot = [IO.Path]::GetFullPath([IO.Path]::GetTempPath())
$root = Join-Path $tempRoot ("envelope-update-test-" + [Guid]::NewGuid().ToString('N'))
$writer = Join-Path $PSScriptRoot 'write-android-update-manifest.ps1'
$verifier = Join-Path $PSScriptRoot 'verify-android-update-manifest.ps1'
$initializer = Join-Path $PSScriptRoot 'init-android-release-signing.ps1'
$first = Join-Path $root 'first'
$other = Join-Path $root 'other'
$apk = Join-Path $root 'test.apk'
$manifest = Join-Path $root 'test.update.json'
$signing = Join-Path $first 'apps/envelope_app/android/signing'
try {
    [IO.Directory]::CreateDirectory($root) | Out-Null
    [IO.File]::WriteAllText($apk, 'local test fixture')
    Assert-ManifestFailure { & $writer -RepoRoot $first -ApkPath $apk -OutputPath $apk } 'Unsafe update manifest'
    if ([IO.Directory]::Exists($signing)) { throw 'Invalid output triggered key generation' }
    $results = @(1..3 | ForEach-Object -Parallel {
        $ErrorActionPreference = 'Stop'
        $script = $using:writer
        $target = if ($_ -eq 1) { $using:manifest } else { Join-Path $using:root "concurrent-$_.json" }
        & $script -RepoRoot $using:first -ApkPath $using:apk -VersionCode 123 -OutputPath $target
        $target
    } -ThrottleLimit 3)
    if ($results.Count -ne 3) { throw 'Concurrent manifest signing did not finish' }
    foreach ($target in $results) {
        & $verifier -RepoRoot $first -ManifestPath $target -ApkPath $apk
    }
    $publishedName = ([IO.File]::ReadAllText($manifest) | ConvertFrom-Json).signature.public_key
    $published = Join-Path $root $publishedName
    $private = Join-Path $signing 'update-manifest-private.pem'
    $oldPublic = Join-Path $signing 'update-manifest-public.pem'
    foreach ($path in $apk, $private, $oldPublic, $published) {
        $beforeHash = (Get-FileHash -LiteralPath $path).Hash
        $aliasPath = Join-Path (Split-Path -Parent $path) ("." + [IO.Path]::DirectorySeparatorChar + [IO.Path]::GetFileName($path))
        Assert-ManifestFailure { & $writer -RepoRoot $first -ApkPath $apk -OutputPath $aliasPath } 'Unsafe update manifest'
        if ((Get-FileHash -LiteralPath $path).Hash -cne $beforeHash) { throw 'Output overwrote a protected file' }
    }
    $unrelated = Join-Path $root 'existing.json'
    [IO.File]::WriteAllText($unrelated, '{}')
    Assert-ManifestFailure { & $writer -RepoRoot $first -ApkPath $apk -OutputPath $unrelated } 'non-manifest'
    if ([IO.File]::ReadAllText($unrelated) -cne '{}') { throw 'Existing unrelated file overwritten' }
    $priorManifest = (Get-FileHash -LiteralPath $manifest).Hash
    [IO.File]::WriteAllText($published, 'conflicting public output')
    Assert-ManifestFailure { & $writer -RepoRoot $first -ApkPath $apk } 'Unsafe public key'
    if ((Get-FileHash -LiteralPath $manifest).Hash -cne $priorManifest -or
        [IO.File]::ReadAllText($published) -cne 'conflicting public output') { throw 'Conflict changed published outputs' }
    [IO.File]::Delete($published)
    & $writer -RepoRoot $first -ApkPath $apk -VersionCode 123
    & $verifier -RepoRoot $first -ManifestPath $manifest -ApkPath $apk
    [IO.File]::AppendAllText($apk, '!')
    Assert-ManifestFailure { & $verifier -RepoRoot $first -ManifestPath $manifest -ApkPath $apk } 'size mismatch'
    & $writer -RepoRoot $other -ApkPath $apk -VersionCode 124
    Assert-ManifestFailure { & $verifier -RepoRoot $first -ManifestPath $manifest -ApkPath $apk } 'key ID'
    $public = Join-Path $other 'apps/envelope_app/android/signing/update-manifest-public.pem'
    & $verifier -RepoRoot $first -ManifestPath $manifest -PublicKeyPath $public -ApkPath $apk
    $hash = (Get-FileHash -LiteralPath $private).Hash
    Copy-Item -LiteralPath $public -Destination $oldPublic -Force
    Assert-ManifestFailure { & $writer -RepoRoot $first -ApkPath $apk } 'keys do not match'
    Remove-Item -LiteralPath $oldPublic
    Assert-ManifestFailure { & $writer -RepoRoot $first -ApkPath $apk } 'Incomplete update signing'
    if ((Get-FileHash -LiteralPath $private).Hash -cne $hash) { throw 'Existing private key replaced' }
    [IO.File]::WriteAllText((Join-Path $signing 'envelope-release.p12'), 'fixture')
    Assert-ManifestFailure { & $initializer -RepoRoot $first } 'Incomplete release signing'
    $keyStore = Join-Path $other 'apps/envelope_app/android/signing/envelope-release.p12'
    $properties = Join-Path $other 'apps/envelope_app/android/key.properties'
    $releaseHashes = @(1..2 | ForEach-Object -Parallel {
        $ErrorActionPreference = 'Stop'
        $script = $using:initializer
        & $script -RepoRoot $using:other
        (Get-FileHash -LiteralPath $using:keyStore).Hash
    } -ThrottleLimit 2)
    if ($releaseHashes.Count -ne 2 -or $releaseHashes[0] -cne $releaseHashes[1]) {
        throw 'Parallel release initialization changed keys'
    }
    $fixtureConfig = ConvertFrom-StringData ([IO.File]::ReadAllText($properties))
    $fixtureVariable = 'ENVELOPE_TEST_KEY_' + [Guid]::NewGuid().ToString('N')
    try {
        [Environment]::SetEnvironmentVariable($fixtureVariable, $fixtureConfig.storePassword)
        $null = & keytool -list -storetype PKCS12 -keystore $keyStore -alias $fixtureConfig.keyAlias -storepass:env $fixtureVariable 2>&1
        if ($LASTEXITCODE -ne 0) { throw 'Generated release properties do not unlock the test keystore' }
    } finally {
        [Environment]::SetEnvironmentVariable($fixtureVariable, [Management.Automation.Language.NullString]::Value)
    }
    $propertiesHash = (Get-FileHash -LiteralPath $properties).Hash
    if ($IsWindows) {
        # Block just the second publish to exercise rollback of the first file.
        $held = [IO.File]::OpenRead($properties)
        try {
            try { & $initializer -RepoRoot $other -Force; throw 'Expected blocked properties replacement' }
            catch [IO.IOException] { }
        } finally { $held.Dispose() }
        if ((Get-FileHash -LiteralPath $keyStore).Hash -cne $releaseHashes[0] -or
            (Get-FileHash -LiteralPath $properties).Hash -cne $propertiesHash) { throw 'Failed rotation damaged the original pair' }
    }
    if (Get-ChildItem -LiteralPath $root -Filter '*.tmp' -File -Recurse -Force) { throw 'Unremoved temporary signing files' }
    Write-Host '[PASS] Trusted keys, APK size, concurrent signing, protected paths and failed release rotation rollback.'
} finally {
    if (Test-Path -LiteralPath $root) {
        $resolved = (Resolve-Path -LiteralPath $root).Path
        if ($resolved -cne $root -or (Split-Path -Parent $resolved) -ine $tempRoot.TrimEnd('\', '/')) {
            throw 'Unexpected temporary signing directory'
        }
        Remove-Item -LiteralPath $resolved -Recurse -Force
    }
}
