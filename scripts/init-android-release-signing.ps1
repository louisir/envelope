param(
    [string]$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path,
    [switch]$Force
)

$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot 'android-signing-files.ps1')

function New-Base64UrlSecret {
    param([int]$ByteCount = 32)

    $bytes = [byte[]]::new($ByteCount)
    [System.Security.Cryptography.RandomNumberGenerator]::Fill($bytes)
    return [Convert]::ToBase64String($bytes).TrimEnd("=") -replace "\+", "-" -replace "/", "_"
}

$androidRoot = Join-Path $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($RepoRoot) "apps\envelope_app\android"
$signingDir = Join-Path $androidRoot "signing"
$keyPropertiesPath = Join-Path $androidRoot "key.properties"
$keystoreRelativePath = "signing/envelope-release.p12"
$keystorePath = Join-Path $androidRoot ($keystoreRelativePath -replace "/", [IO.Path]::DirectorySeparatorChar)
$keyAlias = "envelope-release"

$signingLock = Enter-AndroidSigningLock $signingDir
try {
    $hasProperties = Test-Path -LiteralPath $keyPropertiesPath -PathType Leaf
    $hasKeystore = Test-Path -LiteralPath $keystorePath -PathType Leaf
    if (-not $Force -and $hasProperties -ne $hasKeystore) {
        throw 'Incomplete release signing state. Restore the matching key.properties and keystore before building.'
    }
    if ($hasProperties -and $hasKeystore -and -not $Force) {
        Write-Host "Android release signing already initialized: $keyPropertiesPath"
        Write-Host "Keystore: $keystorePath"
        return
    }
    $keytool = (Get-Command keytool -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
    $id = [Guid]::NewGuid().ToString('N')
    $stagedStore = Join-Path $signingDir "$id.p12"
    $stagedProperties = Join-Path $signingDir "$id.properties"
    $passwordName = "ENVELOPE_SIGNING_PASSWORD_$id"
    $storePassword = New-Base64UrlSecret
    try {
        # Keep the release password out of process command lines.
        [Environment]::SetEnvironmentVariable($passwordName, $storePassword)
        try {
            $keyArguments = @(
                '-genkeypair', '-keystore', $stagedStore, '-storetype', 'PKCS12',
                '-storepass:env', $passwordName, '-keypass:env', $passwordName,
                '-alias', $keyAlias, '-keyalg', 'RSA', '-keysize', '4096', '-validity', '36500',
                '-dname', 'CN=Envelope Android Release, OU=Envelope, O=Envelope Project'
            )
            # keytool writes progress to stderr, including on success. A parallel
            # PowerShell caller otherwise receives those lines as error records.
            $keytoolOutput = & $keytool @keyArguments 2>&1
            if ($LASTEXITCODE -ne 0) {
                throw "keytool failed with exit code ${LASTEXITCODE}: $($keytoolOutput -join [Environment]::NewLine)"
            }
        } finally {
            [Environment]::SetEnvironmentVariable($passwordName, [Management.Automation.Language.NullString]::Value)
        }
        $properties = @(
            "storeFile=$keystoreRelativePath", "storePassword=$storePassword",
            "keyAlias=$keyAlias", "keyPassword=$storePassword", ''
        ) -join [Environment]::NewLine
        Write-AndroidSigningFile $stagedProperties ([Text.Encoding]::ASCII.GetBytes($properties))
        Install-AndroidSigningPair $stagedStore $keystorePath $stagedProperties $keyPropertiesPath -Replace:$Force
    } finally {
        [IO.File]::Delete($stagedStore)
        [IO.File]::Delete($stagedProperties)
    }
} finally {
    $signingLock.Dispose()
}

Write-Host "Created Android release signing config: $keyPropertiesPath"
Write-Host "Created Android release keystore: $keystorePath"
Write-Host "Back up both files. Losing them prevents compatible APK upgrades outside Play App Signing."
