# Executed on the VM in the private SSH session, never in a desktop session.
$env:DOTNET_DISABLE_GUI_ERRORS='1'
$bin=Join-Path $root 'BINNAME'
$relay=Join-Path $root 'relay-RUNID'
$state=Join-Path $root 'state'
if(Get-Process -Name Envelope.Windows.Acceptance,Envelope.Windows.LabRelay -ErrorAction SilentlyContinue){throw 'busy'}
if(Test-Path $relay){throw 'reused relay'}
$proxy=Start-Process -FilePath "$bin\Envelope.Windows.LabRelay.exe" -ArgumentList ('"'+$relay+'"') -WindowStyle Hidden -PassThru -WorkingDirectory $bin
try {
    foreach($i in 1..60){if(Test-Path "$relay\ready.json"){break};Start-Sleep -Milliseconds 250}
    $status=Get-Content "$relay\ready.json" -Raw|ConvertFrom-Json
    if(!$status.ok -or $status.host -ne 'LABHOST' -or $status.pid -ne $proxy.Id){throw 'relay'}
    $signal=Join-Path $state 'PHASE'
    if(!(Test-Path $signal)){[IO.File]::Open($signal,'CreateNew').Dispose()}
    $file=Join-Path $state 'out\RESULT.json'
    if(Test-Path $file){throw 'old output'}
    $sw=[Diagnostics.Stopwatch]::StartNew()
    $worker=Start-Process -FilePath "$bin\Envelope.Windows.Acceptance.exe" -ArgumentList ('"'+$state+'"') -WindowStyle Hidden -PassThru -WorkingDirectory $bin
    [IO.File]::WriteAllText("$relay\worker.tmp",$worker.Id.ToString())
    [IO.File]::Move("$relay\worker.tmp","$relay\worker.pid")
    while(!(Test-Path $file) -and !$worker.HasExited -and $sw.ElapsedMilliseconds -lt 80000){Start-Sleep -Milliseconds 8}
    $us=[Math]::Ceiling($sw.Elapsed.Ticks/10)
    if(!$worker.WaitForExit(15000) -or $worker.ExitCode -ne 0){throw 'worker'}
    [IO.File]::Move($file,"$relay\result.json")
    if('PHASE' -eq 'fill10000'){[IO.File]::Move($signal,"$relay\filled")}
    $size=(Get-ChildItem "$state\local" -File -Recurse|Measure-Object Length -Sum).Sum
    "elapsed=$us size=$size"
} finally {
    $null=New-Item -ItemType File -Path "$relay\stop" -Force
    if(!$proxy.WaitForExit(5000)){throw 'relay exit'}
}
