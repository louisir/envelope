"""Extract the exact portable build into an unused directory, no WPF startup."""
from pathlib import Path
import sys,json,hashlib,re,zipfile,os
from phones import live,lab,require,ROOT
out=Path(sys.argv[1]).resolve(strict=True)
archive=Path(sys.argv[2]).resolve(strict=True)
require(out.is_relative_to(ROOT/'artifacts/acceptance') and archive.is_relative_to(ROOT/'target/portable'),'paths')
sha=lambda data:hashlib.sha256(data).hexdigest()
digest=sha(archive.read_bytes())
require(digest in (out/'windows.log').read_text('utf8').lower(),'package digest')
def verify(name):
    return name in ['Live.dll','Live.deps.json','Live.runtimeconfig.json']
extra=[f for f in (out/'probe17').iterdir() if verify(f.name)]
require(len(extra)==3,'probe')
with zipfile.ZipFile(archive) as z:
    require(all(not Path(f).is_absolute() and '..' not in Path(f).parts for f in z.namelist()),'zip path')
    files={name:sha(z.read(name)) for name in ('Envelope.Windows.exe','envelope_ffi.dll','Envelope.Windows.Core.dll','Envelope.Windows.dll','envelope-ha.json')}
    for f in extra:files[f.name]=sha(f.read_bytes())
profile=lab.read(lab.PROFILE)
vm=live.VM(profile,'live'+str(int(sys.argv[3])))
try:
    live.require_idle_windows(out,vm)
    require(vm.ps('Test-Path $root').strip()=='False','occupied')
    vm.ps('New-Item -ItemType Directory $root|Out-Null')
    vm.sftp.put(str(archive),vm.root+'portable.zip')
    for f in extra:vm.sftp.put(str(f),vm.root+f.name)
    code=r"""
$zip=Join-Path $root 'portable.zip'
if ((Get-FileHash $zip).Hash -ne '__HASH__'){throw 'zip digest'}
$dest=Join-Path $root 'portable'
Expand-Archive -LiteralPath $zip -DestinationPath $dest
$probe=Join-Path $root 'readonly'
New-Item -ItemType Directory $probe|Out-Null
$entries=ConvertFrom-Json '__FILES__'
foreach($p in $entries.psobject.Properties){
    $n=$p.Name
    $src=if($n -like 'Live.*'){Join-Path $root $n}else{Join-Path $dest $n}
    if((Get-FileHash $src).Hash -ne $p.Value){throw 'component hash'}
    if($n -notin 'Envelope.Windows.exe','Envelope.Windows.dll'){Copy-Item -LiteralPath $src -Destination $probe}
}
$env:DOTNET_DISABLE_GUI_ERRORS='1'
$env:ENVELOPE_HA_FFI_LIBRARY=Join-Path $probe 'envelope_ffi.dll'
$env:ENVELOPE_FFI_PATH=$env:ENVELOPE_HA_FFI_LIBRARY
Write-Output "checked zip __HASH__"
& dotnet (Join-Path $probe 'Live.dll')
Write-Output "probe=$LASTEXITCODE"
""".replace('__HASH__',digest).replace('__FILES__',json.dumps(files))
    result=vm.ps(code,timeout=180)
    (out/('vm-'+sys.argv[3]+'.log')).write_text(result,'utf8')
    require('probe=0' in result and result.count('"verified":true')==3,'VM status')
    print('VM verified',digest,flush=True)
finally:vm.close()

