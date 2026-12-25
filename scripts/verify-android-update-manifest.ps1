param(
    [Parameter(Mandatory = $true)]
    [string]$ManifestPath,
    [string]$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path,
    [string]$ApkPath = "",
    [string]$PublicKeyPath = ""
)

$ErrorActionPreference = "Stop"

function ConvertFrom-Base64Url {
    param([string]$Text)

    $value = $Text.Replace("-", "+").Replace("_", "/")
    switch ($value.Length % 4) {
        2 { $value += "==" }
        3 { $value += "=" }
        1 { throw "Invalid base64url length" }
    }
    return [Convert]::FromBase64String($value)
}

function Get-Utf8Bytes {
    param([string]$Text)

    return [System.Text.Encoding]::UTF8.GetBytes($Text)
}

function ConvertFrom-ManifestJson {
    param([string]$Json)

    $convertFromJson = Get-Command ConvertFrom-Json
    if ($convertFromJson.Parameters.ContainsKey("DateKind")) {
        return $Json | ConvertFrom-Json -DateKind String
    }

    return $Json | ConvertFrom-Json
}

$manifest = ConvertFrom-ManifestJson (Get-Content -LiteralPath $ManifestPath -Raw)
if ($manifest.signature.alg -ne "RSA-PSS-SHA256") {
    throw "Unsupported update manifest signature algorithm: $($manifest.signature.alg)"
}

if ([string]::IsNullOrWhiteSpace($PublicKeyPath)) {
    # The manifest's public_key field is an unsigned distribution hint.
    # Verification always starts from an independently selected key.
    $PublicKeyPath = Join-Path $RepoRoot "apps\envelope_app\android\signing\update-manifest-public.pem"
}

if (-not (Test-Path -LiteralPath $PublicKeyPath -PathType Leaf)) {
    throw "Update manifest public key not found: $PublicKeyPath"
}

$publicPem = Get-Content -LiteralPath $PublicKeyPath -Raw
$publicHash = [System.Security.Cryptography.SHA256]::HashData([Text.Encoding]::UTF8.GetBytes($publicPem))
$keyId = -join ($publicHash[0..15] | ForEach-Object { $_.ToString("x2") })
if ($manifest.signature.key_id -cne $keyId) {
    throw "Update manifest key ID does not match the trusted key."
}
$signedJson = $manifest.signed | ConvertTo-Json -Depth 16 -Compress
$signatureBytes = ConvertFrom-Base64Url $manifest.signature.value
$rsa = [System.Security.Cryptography.RSA]::Create()
try {
    $rsa.ImportFromPem($publicPem)
    $verified = $rsa.VerifyData(
        (Get-Utf8Bytes $signedJson),
        $signatureBytes,
        [System.Security.Cryptography.HashAlgorithmName]::SHA256,
        [System.Security.Cryptography.RSASignaturePadding]::Pss
    )
}
finally {
    $rsa.Dispose()
}

if (-not $verified) {
    throw "Update manifest signature verification failed."
}
if ($manifest.signed.schema -cne 'com.iamlouis.envelope.update.v1' -or
    $manifest.signed.product -cne 'envelope' -or $manifest.signed.platform -cne 'android' -or
    $manifest.signed.package -cne 'com.iamlouis.envelope') {
    throw "Unexpected Android update manifest target."
}

if (-not [string]::IsNullOrWhiteSpace($ApkPath)) {
    if ((Get-Item -LiteralPath $ApkPath).Length -ne $manifest.signed.size_bytes) {
        throw "APK size mismatch."
    }
    $expectedHash = $manifest.signed.sha256.ToString().ToLowerInvariant()
    $actualHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $ApkPath).Hash.ToLowerInvariant()
    if ($actualHash -ne $expectedHash) {
        throw "APK SHA256 mismatch: $actualHash != $expectedHash"
    }
}

Write-Host "Update manifest signature verified: $ManifestPath"
