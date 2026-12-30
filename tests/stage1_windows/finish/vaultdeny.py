"""Exercise write denial only in a new disposable Windows test vault."""
from pathlib import Path
import os, json, re, subprocess, shutil
from guard_round import require, LABELS, OTHER, uuid, s
from session_1230 import run

DENY=r"""
$ErrorActionPreference='Stop'
$p=[Environment]::GetEnvironmentVariable('ENVELOPE_TEST_VAULT','Process')
$folder=Get-Item -Force -LiteralPath $p
if ($folder.Name -ne 'vault' -or $folder.Parent.Name -notmatch '^[0-9a-f]{32}$' -or
    $folder.Parent.Parent.Name -notmatch '^batch-[0-9a-f]{32}$' -or
    $folder.Parent.Parent.Parent.Name -notmatch '^Envelope-D7-\d+$' -or
    $folder.Parent.Parent.Parent.Parent.FullName -ne "$env:LOCALAPPDATA\Temp") {throw 'wrong vault'}
foreach($f in @($folder,$folder.Parent,$folder.Parent.Parent,$folder.Parent.Parent.Parent)){
 if($f.Attributes -band [IO.FileAttributes]::ReparsePoint){throw 'link'}
}
$before=Get-Acl -LiteralPath $p
$copy=Get-Acl -LiteralPath $p
$sid=[Security.Principal.WindowsIdentity]::GetCurrent().User
$rule=[Security.AccessControl.FileSystemAccessRule]::new($sid,[Security.AccessControl.FileSystemRights]::CreateFiles,[Security.AccessControl.AccessControlType]::Deny)
$copy.AddAccessRule($rule)
try {
 Set-Acl -LiteralPath $p -AclObject $copy
 $probe=Join-Path $p ('acl-'+[guid]::NewGuid().ToString('N'))
 try {[IO.File]::WriteAllBytes($probe,[byte[]]@(1));throw 'write accepted'} catch [UnauthorizedAccessException] {}
 [Console]::WriteLine('denied')
 [void][Console]::ReadLine()
} finally {
 Set-Acl -LiteralPath $p -AclObject $before
 if ((Get-Acl -LiteralPath $p).Sddl -ne $before.Sddl){throw 'restore'}
 [Console]::WriteLine('restored')
}
"""


def vaultdeny(b):
    b.start()
    who='U-W'
    peer='V-W'
    with b.sessions('before'):
        b.exchange(peer,'text',[d for d in LABELS if d!=peer],key=b.key_for(who),texts=[uuid.uuid4().hex])
        before=b.snapshot(LABELS)
    path=b.local/b.names[who]/'vault'
    require(path.resolve()==path and path.is_dir(),'local vault')
    def hashes():
        return {p.name:s.sha(p) for p in path.iterdir() if p.is_file()}
    b.case='protected'
    with b.sessions('protected',[who]):
        current=b.call(who,'rows',snapshot=True,detail=True)
        require(current['rows']==before[who]['rows'],'baseline')
        saved=hashes()
        worker=b.workers[who]
        with subprocess.Popen([shutil.which('pwsh'),'-NoLogo','-NoProfile','-NonInteractive','-Command',DENY],
            env=dict(os.environ,ENVELOPE_TEST_VAULT=str(path)),stdin=subprocess.PIPE,stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,text=True,creationflags=s.live.FLAGS) as proc:
            try:
                require(proc.stdout.readline().strip()=='denied','ACL setup')
                worker.send(json.dumps(dict(op='text',key=b.key_for(peer),texts=['blocked-'+uuid.uuid4().hex])))
                while True:
                    event=json.loads(worker.stdout.readline())
                    if 'http' not in event:break
                    require(not event['http'].endswith('/envelopes'),'upload before durable write')
                    b.log(who,event)
                require(event.get('error')=='SecureStoreException' and
                        any('SaveStateUnlockedAsync' in item for item in event.get('stack',[])),
                        'actual vault write '+str(event.get('error'))+' '+str(list(event)))
                require(worker.proc.wait(timeout=15)==1,'failed worker')
                worker.interrupted=True
                require(saved and saved==hashes(),'write side effect')
            finally:
                rest,err=proc.communicate(input='finish\n',timeout=20)
                require(proc.returncode==0 and 'restored' in rest,'ACL restore '+err[:80])
        b.log('denied',dict(observed_type=event['error'],failure='SaveStateUnlockedAsync',before=saved,after=hashes(),restored=True))
    with b.sessions('retry'):
        for d in LABELS:
            r=b.call(d,'rows',snapshot=True)
            require(r['rows']==before[d]['rows'] and r['sent']==before[d]['sent'] and
                    sorted(r['received'])==sorted(before[d]['received']),'state changed '+d)
        for d in LABELS:
            b.exchange(d,'text',[t for t in LABELS if t!=d],key=b.key_for(OTHER[d]),texts=[uuid.uuid4().hex])
    b.finish()


if __name__=='__main__':run(vaultdeny)

