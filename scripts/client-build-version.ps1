# Shared version reservation for Android and WPF build entry points.
# Keep state outside target/ so cargo clean cannot reset the build count.
function New-ClientBuildMetadata {
    param([ValidateSet('Android', 'Windows')][string]$Platform, [string]$AppVersion, [int]$AndroidVersionCode = 0)
    if ($AppVersion -notmatch '\A0\.([1-9][0-9]*)\.([0-9]{6}\.[0-9]{6}\.[0-9]{3})\z') {
        throw 'AppVersion must be 0.<build_times>.<yyMMdd.HHmmss.fff> with a positive build count.'
    }
    $count = [long]$Matches[1]
    $timestamp = $Matches[2]
    if ($count -gt 2100000000 -or
        ($Platform -eq 'Android' -and ($AndroidVersionCode -lt $count -or $AndroidVersionCode -gt 2100000000)) -or
        ($Platform -eq 'Windows' -and $AndroidVersionCode -ne 0)) {
        throw 'Build count/version code exceeds Android versionCode limits or is inconsistent.'
    }
    $parsed = [DateTime]::MinValue
    if (-not [DateTime]::TryParseExact("20$timestamp", 'yyyyMMdd.HHmmss.fff',
        [Globalization.CultureInfo]::InvariantCulture, [Globalization.DateTimeStyles]::None, [ref]$parsed)) {
        throw "Invalid build timestamp: $timestamp"
    }
    # CLR/Win32 numeric version components are limited to 0..65534.
    # ProductVersion/InformationalVersion carries the full human-readable version.
    $high = [int][Math]::Floor($count / 65535)
    $low = [int]($count % 65535)
    [PSCustomObject]@{
        Platform = $Platform
        AppVersion = $AppVersion
        BuildTimes = [int]$count
        BuildTimestamp = $timestamp
        AndroidVersionCode = $AndroidVersionCode
        WindowsVersion = "0.$high.$low"
    }
}

function Get-ClientBuildTimestamp {
    try { $zone = [TimeZoneInfo]::FindSystemTimeZoneById('China Standard Time') }
    catch { $zone = [TimeZoneInfo]::FindSystemTimeZoneById('Asia/Shanghai') }
    [TimeZoneInfo]::ConvertTimeFromUtc([DateTime]::UtcNow, $zone).ToString('yyMMdd.HHmmss.fff', [Globalization.CultureInfo]::InvariantCulture)
}

function Resolve-ClientBuildVersion {
    param(
        [Parameter(Mandatory = $true)][string]$RepoRoot,
        [Parameter(Mandatory = $true)][ValidateSet('Android', 'Windows')][string]$Platform,
        [string]$AppVersion = '',
        [string]$BuildTimestamp = '',
        [object]$BuildMetadata = $null
    )
    if ($null -ne $BuildMetadata) {
        $validated = New-ClientBuildMetadata -Platform $Platform -AppVersion $BuildMetadata.AppVersion -AndroidVersionCode $BuildMetadata.AndroidVersionCode
        if ((-not [string]::IsNullOrWhiteSpace($AppVersion) -and $AppVersion -cne $validated.AppVersion) -or
            $BuildMetadata.Platform -ine $Platform -or
            ($BuildTimestamp -and $BuildTimestamp -cne $validated.BuildTimestamp) -or
            $BuildMetadata.BuildTimes -ne $validated.BuildTimes -or
            $BuildMetadata.BuildTimestamp -cne $validated.BuildTimestamp -or
            $BuildMetadata.WindowsVersion -cne $validated.WindowsVersion) {
            throw 'Supplied build metadata is inconsistent.'
        }
        return $validated
    }

    $stateDir = Join-Path ([IO.Path]::GetFullPath($RepoRoot)) '.build'
    [IO.Directory]::CreateDirectory($stateDir) | Out-Null
    $statePath = Join-Path $stateDir 'client-version.json'
    $lockPath = Join-Path $stateDir 'client-version.lock'
    $lock = $null
    $temporaryPath = $null
    $deadline = [DateTime]::UtcNow.AddSeconds(30)
    while ($null -eq $lock) {
        try {
            $lock = [IO.File]::Open($lockPath, [IO.FileMode]::OpenOrCreate, [IO.FileAccess]::ReadWrite, [IO.FileShare]::None)
        } catch [IO.IOException] {
            if ([DateTime]::UtcNow -ge $deadline) { throw 'Timed out waiting for the client build version lock.' }
            Start-Sleep -Milliseconds 100
        }
    }
    try {
        # First builds under the requested scheme are Windows 13 / Android 113.
        $state = [PSCustomObject]@{
            schema = 2
            windows = [PSCustomObject]@{ build_times = 12 }
            android = [PSCustomObject]@{ build_times = 112; android_version_code = 0 }
        }
        if ([IO.File]::Exists($statePath)) {
            $savedState = [IO.File]::ReadAllText($statePath) | ConvertFrom-Json
            if ($savedState.schema -eq 1 -and
                [string]$savedState.build_times -match '^\d+$' -and
                [string]$savedState.android_version_code -match '^\d+$') {
                # Migrate the superseded shared counter, preserving upgrade codes.
                $state.android.android_version_code = [long]$savedState.android_version_code
            } elseif ($savedState.schema -eq 2) {
                $state = $savedState
            } else {
                throw "Invalid build counter state: $statePath"
            }
            if ([string]$state.windows.build_times -notmatch '^\d+$' -or
                [string]$state.android.build_times -notmatch '^\d+$' -or
                [string]$state.android.android_version_code -notmatch '^\d+$' -or
                [long]$state.windows.build_times -lt 12 -or [long]$state.android.build_times -lt 112 -or
                [long]$state.windows.build_times -gt 2100000000 -or [long]$state.android.build_times -gt 2100000000 -or
                [long]$state.android.android_version_code -gt 2100000000 -or
                ([long]$state.android.build_times -gt 112 -and [long]$state.android.android_version_code -eq 0) -or
                ([long]$state.android.android_version_code -gt 0 -and [long]$state.android.android_version_code -lt [long]$state.android.build_times)) {
                throw "Inconsistent build counter state: $statePath"
            }
            foreach ($savedPlatform in 'Windows', 'Android') {
                $entry = $state.$savedPlatform
                if ($entry.PSObject.Properties['app_version']) {
                    $recorded = New-ClientBuildMetadata -Platform $savedPlatform -AppVersion $entry.app_version -AndroidVersionCode $entry.android_version_code
                    if ($recorded.BuildTimes -ne [long]$entry.build_times) {
                        throw "Saved $savedPlatform version disagrees with build count: $statePath"
                    }
                }
            }
        }
        $platformKey = $Platform.ToLowerInvariant()
        $previousCount = [long]$state.$platformKey.build_times
        $count = $previousCount + 1
        $utcNow = [DateTime]::UtcNow
        if (-not $BuildTimestamp) { $BuildTimestamp = Get-ClientBuildTimestamp }
        # Older releases used seconds since 2026-01-01 as versionCode. Retain
        # that floor during migration so the new display scheme can upgrade them.
        $epoch = [DateTime]::new(2026, 1, 1, 0, 0, 0, [DateTimeKind]::Utc)
        $code = 0L
        if ($Platform -eq 'Android') {
            $previousCode = [long]$state.android.android_version_code
            $code = [Math]::Max([Math]::Max($previousCode + 1, $count), [Math]::Floor(($utcNow - $epoch).TotalSeconds))
        }
        if ($code -gt 2100000000) { throw 'Android versionCode limit reached.' }
        if ([string]::IsNullOrWhiteSpace($AppVersion)) { $AppVersion = "0.$count.$BuildTimestamp" }
        $metadata = New-ClientBuildMetadata -Platform $Platform -AppVersion $AppVersion -AndroidVersionCode ([int]$code)
        if ($metadata.BuildTimes -ne $count) {
            throw "AppVersion build count must be the next reserved count ($count)."
        }
        if ($PSBoundParameters.ContainsKey('BuildTimestamp') -and $metadata.BuildTimestamp -cne $BuildTimestamp) {
            throw 'AppVersion timestamp does not match the paired build timestamp.'
        }
        $state.$platformKey = [PSCustomObject]@{
            build_times = $metadata.BuildTimes
            android_version_code = $metadata.AndroidVersionCode
            app_version = $metadata.AppVersion
            reserved_at_utc = $utcNow.ToString('yyyy-MM-ddTHH:mm:ss.fffZ', [Globalization.CultureInfo]::InvariantCulture)
        }
        $newState = $state | ConvertTo-Json -Depth 4
        $temporaryPath = Join-Path $stateDir ("client-version.$([Guid]::NewGuid().ToString('N')).tmp")
        [IO.File]::WriteAllText($temporaryPath, $newState, [Text.UTF8Encoding]::new($false))
        if ([IO.File]::Exists($statePath)) { [IO.File]::Replace($temporaryPath, $statePath, [Management.Automation.Language.NullString]::Value) }
        else { [IO.File]::Move($temporaryPath, $statePath) }
        return $metadata
    } finally {
        if ($null -ne $temporaryPath -and [IO.File]::Exists($temporaryPath)) { [IO.File]::Delete($temporaryPath) }
        $lock.Dispose()
    }
}
