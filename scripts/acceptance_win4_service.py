"""Isolate the live90 VM worker in a noninteractive LocalService DPAPI profile.

The SSH identity owns the relay, launcher, and control channel. The one-shot
task has no triggers. Only its child wrapper owns the acceptance process.
"""
import hashlib
import re


_SERVICE = r"""
    if ($root -ne (Join-Path $env:LOCALAPPDATA 'EnvelopeAcceptance\live90')) {throw 'run'}
    $sid=[Security.Principal.SecurityIdentifier]::new('S-1-5-19')
    $task='EnvelopeAcceptance-live90-RUNID'
    $mark="$state\worker-RUNID"
    $made=$false
    $granted=@{}
    function Test-EnvelopeGrant($acl) {
        foreach ($rule in $acl.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier])) {
            if ($rule.IdentityReference -eq $sid) {return $true}
        }
        return $false
    }
    function Grant-EnvelopeFolder($path,$rights) {
        if ((Get-Item -LiteralPath $path -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) {throw 'link'}
        $acl=Get-Acl -LiteralPath $path
        if (Test-EnvelopeGrant $acl) {throw 'stale grant'}
        $ace=[Security.AccessControl.FileSystemAccessRule]::new($sid,$rights,'ContainerInherit,ObjectInherit','None','Allow')
        $acl.AddAccessRule($ace)
        $granted[$path]=$ace
        Set-Acl -LiteralPath $path -AclObject $acl
    }
    $job=@'
$ErrorActionPreference='Stop'
if ([Security.Principal.WindowsIdentity]::GetCurrent().User.Value -ne 'S-1-5-19') {throw 'principal'}
$env:DOTNET_DISABLE_GUI_ERRORS='1'
$env:DOTNET_PROCESSOR_COUNT='2'
$env:DOTNET_CLI_TELEMETRY_OPTOUT='1'
$env:ENVELOPE_WIN4_MONO_EPOCH_MS='EPOCHVALUE'
Remove-Item Env:ENVELOPE_LAB_LOCAL_N3 -ErrorAction SilentlyContinue
[Diagnostics.Process]::GetCurrentProcess().PriorityClass='BelowNormal'
$lab=[Text.Encoding]::Unicode.GetString([Convert]::FromBase64String('ROOT64'))
$bin="$lab\BINNAME"
$state="$lab\state"
$mark="$state\worker-RUNID"
if (Test-Path -LiteralPath "$mark.stop") {throw 'cancelled'}
$proc=Start-Process -FilePath "$bin\Envelope.Windows.Acceptance.exe" -ArgumentList ('"'+$state+'"') -WindowStyle Hidden -PassThru -WorkingDirectory $bin
try {
    $proc.PriorityClass='BelowNormal'
    [IO.File]::WriteAllText("$mark.tmp",$proc.Id.ToString())
    [IO.File]::Move("$mark.tmp","$mark.pid")
    $limit=[Diagnostics.Stopwatch]::StartNew()
    while (!$proc.WaitForExit(500)) {
        if ($limit.Elapsed.TotalMinutes -gt 74 -or (Test-Path -LiteralPath "$mark.stop")) {throw 'abort'}
    }
    if ($proc.ExitCode -ne 0) {throw 'worker'}
} finally {
    if (!$proc.HasExited) {$proc.Kill(); $null=$proc.WaitForExit(4000)}
}
exit 0
'@
    $job=$job.Replace('ROOT64',[Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($root)))
    $action=New-ScheduledTaskAction -Execute "$PSHOME\powershell.exe" -Argument (
        '-NoLogo -NoProfile -NonInteractive -WindowStyle Hidden -EncodedCommand '+[Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($job)))
    $principal=New-ScheduledTaskPrincipal -UserId $sid.Value -LogonType ServiceAccount -RunLevel Limited
    $settings=New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Minutes 75) -Hidden -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
    try {
        if (Get-ChildItem -LiteralPath $state -Force -Recurse | Where-Object { $_.Attributes -band [IO.FileAttributes]::ReparsePoint }) {throw 'state link'}
        Grant-EnvelopeFolder $bin 'ReadAndExecute'
        Grant-EnvelopeFolder $state 'Modify'
        $null=Register-ScheduledTask -TaskName $task -Principal $principal -Action $action -Settings $settings
        $made=$true
        Start-ScheduledTask -TaskName $task
        $limit=[Diagnostics.Stopwatch]::StartNew()
        $published=$false
        do {
            if ($proxy.HasExited -or $limit.Elapsed.TotalMinutes -gt 75 -or (Test-Path -LiteralPath $abort)) {throw 'abort'}
            if (!$published -and (Test-Path -LiteralPath "$mark.pid")) {
                $number=[int][IO.File]::ReadAllText("$mark.pid")
                if ($number -le 0) {throw 'pid'}
                [IO.File]::WriteAllText("$relay\worker.tmp",$number.ToString())
                [IO.File]::Move("$relay\worker.tmp","$relay\worker.pid")
                $published=$true
            }
            Start-Sleep -Milliseconds 500
        } while ((Get-ScheduledTask -TaskName $task).State -in 'Running','Queued')
        if (!$published -or (Get-ScheduledTaskInfo -TaskName $task).LastTaskResult -ne 0) {throw 'worker failed'}
    } finally {
        try {
            if ($made) {
                try {
                    if ((Get-ScheduledTask -TaskName $task).State -in 'Running','Queued') {
                        [IO.File]::WriteAllText("$mark.stop",'')
                        foreach ($i in 1..12) {
                            Start-Sleep -Milliseconds 400
                            if ((Get-ScheduledTask -TaskName $task).State -notin 'Running','Queued') {break}
                        }
                        if ((Get-ScheduledTask -TaskName $task).State -in 'Running','Queued') {
                            Stop-ScheduledTask -TaskName $task
                        }
                    }
                } finally {Unregister-ScheduledTask -TaskName $task -Confirm:$false}
            }
        } finally {
            $failed=$false
            foreach ($folder in $granted.Keys) {
                try {
                    $acl=Get-Acl -LiteralPath $folder
                    $acl.RemoveAccessRuleSpecific($granted[$folder])
                    Set-Acl -LiteralPath $folder -AclObject $acl
                    if (Test-EnvelopeGrant (Get-Acl -LiteralPath $folder)) {throw 'grant retained'}
                } catch {$failed=$true}
            }
            if ($failed) {throw 'ACL cleanup'}
        }
    }
"""


def launcher(template):
    """Reuse the regular relay and its cleanup, replacing only the VM worker."""
    head, start, rest = template.partition("    $worker=Start-EnvelopeLabProcess 'Envelope.Windows.Acceptance.exe' $state")
    _, end, tail = rest.partition("    if (!$proxy.HasExited) {")
    if not start or not end or "$proxy=Start-EnvelopeLabProcess" not in head:
        raise ValueError("unexpected Windows launcher")
    return head + _SERVICE + "} finally {\n" + end + tail


def upload(remote, expanded_ps):
    """Avoid cmd.exe length limits. Verify the bytes before parsing in SSH."""
    if (remote.role != "V-W" or remote.run != "live90" or
            remote.root != "AppData/Local/EnvelopeAcceptance/live90/" or
            not re.fullmatch("[a-f0-9]{32}", remote.launch_id) or
            not re.fullmatch("win4-[a-f0-9]{16}", remote.bin) or
            "EnvelopeAcceptance-live90-" + remote.launch_id not in expanded_ps or
            not re.search(r"ENVELOPE_WIN4_MONO_EPOCH_MS='[0-9]{13}'", expanded_ps) or
            any(s in expanded_ps for s in ("BINNAME", "RUNID", "LABHOST", "EPOCHVALUE"))):
        raise ValueError("unexpected VM launcher")
    name = "launch-" + remote.launch_id + ".txt"
    data = expanded_ps.encode("utf-8")
    digest = hashlib.sha256(data).hexdigest()
    with remote.sftp.open(remote.root + name, "wx") as stream:
        stream.write(data)
    return ('$bytes=[IO.File]::ReadAllBytes("$root\\' + name + '");'
            "$hash=[Security.Cryptography.SHA256]::Create();"
            "try{$hex=[BitConverter]::ToString($hash.ComputeHash($bytes)).Replace('-','')}"
            "finally{$hash.Dispose()};"
            "if ($hex -ne '" + digest + "') {throw 'launcher'};"
            "& ([scriptblock]::Create([Text.Encoding]::UTF8.GetString($bytes)))")
