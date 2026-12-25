param(
    [Parameter(Mandatory = $true)]
    [string]$ApkPath,
    [string]$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path,
    [string]$AppVersion = "",
    [string]$VersionCode = "",
    [string]$Channel = "stable",
    [string]$BaseUrl = "",
    [string]$OutputPath = ""
)

$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot 'android-signing-files.ps1')

function ConvertTo-Base64Url {
    param([byte[]]$Bytes)

    return [Convert]::ToBase64String($Bytes).TrimEnd("=") -replace "\+", "-" -replace "/", "_"
}

function Get-Utf8Bytes {
    param([string]$Text)

    return [System.Text.Encoding]::UTF8.GetBytes($Text)
}

function Get-Sha256Bytes {
    param([byte[]]$Bytes)

    $sha256 = [System.Security.Cryptography.SHA256]::Create()
    try {
        return $sha256.ComputeHash($Bytes)
    }
    finally {
        $sha256.Dispose()
    }
}

function New-ManifestSigningKey {
    param(
        [string]$PrivateKeyPath,
        [string]$PublicKeyPath
    )

    $rsa = [System.Security.Cryptography.RSA]::Create(3072)
    try {
        $privatePem = $rsa.ExportPkcs8PrivateKeyPem()
        $publicPem = $rsa.ExportSubjectPublicKeyInfoPem()
        $id = [Guid]::NewGuid().ToString('N')
        $stagedPrivate = "$PrivateKeyPath.$id.tmp"
        $stagedPublic = "$PublicKeyPath.$id.tmp"
        try {
            Write-AndroidSigningFile $stagedPrivate ([Text.Encoding]::ASCII.GetBytes($privatePem + [Environment]::NewLine))
            Write-AndroidSigningFile $stagedPublic ([Text.Encoding]::ASCII.GetBytes($publicPem + [Environment]::NewLine))
            Install-AndroidSigningPair $stagedPrivate $PrivateKeyPath $stagedPublic $PublicKeyPath
        } finally {
            [IO.File]::Delete($stagedPrivate)
            [IO.File]::Delete($stagedPublic)
        }
    }
    finally {
        $rsa.Dispose()
    }
}

$resolvedApk = Resolve-Path -LiteralPath $ApkPath
$apkFile = Get-Item -LiteralPath $resolvedApk.Path
$androidRoot = Join-Path $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($RepoRoot) "apps\envelope_app\android"
$signingDir = Join-Path $androidRoot "signing"
$privateKeyPath = Join-Path $signingDir "update-manifest-private.pem"
$publicKeyPath = Join-Path $signingDir "update-manifest-public.pem"

if ($apkFile.PSIsContainer -or $apkFile.Length -eq 0) { throw 'Expected a non-empty APK file.' }
if ([string]::IsNullOrWhiteSpace($OutputPath)) {
    $OutputPath = [IO.Path]::ChangeExtension($apkFile.FullName, ".update.json")
}
$OutputPath = [IO.Path]::GetFullPath($ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($OutputPath))
$outputDirectory = [IO.Path]::GetDirectoryName($OutputPath)
$outputName = [IO.Path]::GetFileName($OutputPath)
$protected = @($apkFile.FullName, $privateKeyPath, $publicKeyPath,
    (Join-Path $androidRoot 'key.properties'), (Join-Path $signingDir 'envelope-release.p12'))
if ($OutputPath -in $protected -or
    $OutputPath.StartsWith($signingDir + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase) -or
    $outputName -match '^envelope-update-manifest-public-[0-9a-f]{32}\.pem$' -or
    $outputName -match '[. ]$|:' -or -not [IO.Directory]::Exists($outputDirectory)) {
    throw "Unsafe update manifest output path: $OutputPath"
}

$signingLock = Enter-AndroidSigningLock $signingDir
$apkStream = $null
try {
    # Re-signing a previous manifest is supported. Do not truncate unrelated
    # files, aliases of an input or a link pointing into a signing directory.
    $replaceManifest = Test-Path -LiteralPath $OutputPath
    if ($replaceManifest) {
        $previous = Get-Item -LiteralPath $OutputPath -Force
        if ($previous.PSIsContainer -or ($previous.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
            $previous.Length -gt 1MB) {
            throw "Unsafe update manifest output path: $OutputPath"
        }
        try {
            $existing = [IO.File]::ReadAllText($OutputPath) | ConvertFrom-Json
            if ($existing.signed.schema -cne 'com.iamlouis.envelope.update.v1' -or
                $existing.signed.package -cne 'com.iamlouis.envelope') { throw 'Wrong manifest type' }
        } catch {
            throw "Refusing to overwrite a non-manifest file: $OutputPath"
        }
    }
    # Bind the length and hash to the same APK while preparing both outputs.
    $apkStream = [IO.File]::OpenRead($apkFile.FullName)
    if ($apkStream.Length -eq 0) { throw 'Expected a non-empty APK file.' }
    $hasPrivateKey = Test-Path -LiteralPath $privateKeyPath -PathType Leaf
    $hasPublicKey = Test-Path -LiteralPath $publicKeyPath -PathType Leaf
    if ($hasPrivateKey -ne $hasPublicKey) {
        throw 'Incomplete update signing key pair. Restore the missing key before signing.'
    }
    if (-not $hasPrivateKey) {
        New-ManifestSigningKey -PrivateKeyPath $privateKeyPath -PublicKeyPath $publicKeyPath
    }

    $sha256 = (Get-FileHash -Algorithm SHA256 -InputStream $apkStream).Hash.ToLowerInvariant()
    $publicPem = Get-Content -LiteralPath $publicKeyPath -Raw
    $publicHash = Get-Sha256Bytes (Get-Utf8Bytes $publicPem)
    $keyId = -join ($publicHash[0..15] | ForEach-Object { $_.ToString("x2") })
    $publicKeyOutputPath = Join-Path $outputDirectory "envelope-update-manifest-public-$keyId.pem"
    if ($publicKeyOutputPath -in $protected -or $publicKeyOutputPath -eq $OutputPath) {
        throw "Unsafe public key output path: $publicKeyOutputPath"
    }
    $fileName = $apkFile.Name
    $url = $null
    if (-not [string]::IsNullOrWhiteSpace($BaseUrl)) {
        $url = $BaseUrl.TrimEnd("/") + "/" + $fileName
    }

    $signed = [ordered]@{
        schema = "com.iamlouis.envelope.update.v1"
        product = "envelope"
        platform = "android"
        package = "com.iamlouis.envelope"
        channel = $Channel
        app_version = $AppVersion
        android_version_code = $VersionCode
        file_name = $fileName
        url = $url
        size_bytes = $apkStream.Length
        sha256 = $sha256
        created_at_utc = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ss.fffZ")
    }

    $signedJson = $signed | ConvertTo-Json -Depth 16 -Compress
    $privatePem = Get-Content -LiteralPath $privateKeyPath -Raw
    $rsa = [System.Security.Cryptography.RSA]::Create()
    try {
        $rsa.ImportFromPem($privatePem)
        $expectedPublic = [System.Security.Cryptography.RSA]::Create()
        try {
            $expectedPublic.ImportFromPem($publicPem)
            if ($expectedPublic.ExportSubjectPublicKeyInfoPem() -cne $rsa.ExportSubjectPublicKeyInfoPem()) {
                throw 'Update signing keys do not match.'
            }
        } finally {
            $expectedPublic.Dispose()
        }
        $signatureBytes = $rsa.SignData(
            (Get-Utf8Bytes $signedJson),
            [System.Security.Cryptography.HashAlgorithmName]::SHA256,
            [System.Security.Cryptography.RSASignaturePadding]::Pss
        )
    }
    finally {
        $rsa.Dispose()
    }

    $manifest = [ordered]@{
        signed = $signed
        signature = [ordered]@{
            alg = "RSA-PSS-SHA256"
            key_id = $keyId
            public_key = (Split-Path -Leaf $publicKeyOutputPath)
            value = ConvertTo-Base64Url $signatureBytes
        }
    }

    $id = [Guid]::NewGuid().ToString('N')
    $stagedManifest = Join-Path $outputDirectory ".$id.manifest.tmp"
    $stagedPublic = Join-Path $outputDirectory ".$id.public.tmp"
    try {
        $json = ($manifest | ConvertTo-Json -Depth 16) + [Environment]::NewLine
        Write-AndroidSigningFile $stagedManifest ([Text.Encoding]::UTF8.GetBytes($json))
        # Public output is content-addressed. An existing file with different
        # bytes is a collision, never an instruction to overwrite that file.
        if ([IO.File]::Exists($publicKeyOutputPath)) {
            if (([IO.File]::GetAttributes($publicKeyOutputPath) -band [IO.FileAttributes]::ReparsePoint) -or
                (Get-FileHash -LiteralPath $publicKeyOutputPath).Hash -cne (Get-FileHash -LiteralPath $publicKeyPath).Hash) {
                throw "Unsafe public key output path: $publicKeyOutputPath"
            }
        } else {
            Write-AndroidSigningFile $stagedPublic ([IO.File]::ReadAllBytes($publicKeyPath))
            [IO.File]::Move($stagedPublic, $publicKeyOutputPath)
        }
        [IO.File]::Move($stagedManifest, $OutputPath, $replaceManifest)
    } finally {
        [IO.File]::Delete($stagedManifest)
        [IO.File]::Delete($stagedPublic)
    }
} finally {
    if ($null -ne $apkStream) { $apkStream.Dispose() }
    $signingLock.Dispose()
}

Write-Host "Update manifest: $OutputPath"
Write-Host "Manifest public key: $publicKeyOutputPath"
Write-Host "Manifest key id: $keyId"
