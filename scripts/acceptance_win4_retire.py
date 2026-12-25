"""Retire only the two known live90 packages, after immutable reconciliation.

No database, identity, command, launcher or user content is eligible. This
utility neither stops processes nor follows links nor deletes recursively.
"""
import hashlib
from pathlib import Path
import re
import zipfile

if __package__:
    from . import acceptance_win4_remote as remote, acceptance_win4_report as report
    from . import acceptance_live_archive as archive
else:
    import acceptance_win4_remote as remote, acceptance_win4_report as report
    import acceptance_live_archive as archive

live = remote.live
ROOT = live.BASE / 'live90'
PACKAGES = {
    'win4-4a6b579246d58d39':'3cf306eb2a2791f6852b5757c027d8c5426723ef5acda21562258283fe71ad9b',
    'win4-b261efb98e3bfa8e':'428f9883556d822201bd26fa2c3d7270f432ec4bb505aa3e72a3556bfcbd6a35',
}
ROLES = ('V-W','U-A','V-A')


def require(ok):
    if not ok:
        raise ValueError('retirement checks failed')


def source(path):
    require(path.parent == ROOT and path.name == path.stem+'.zip' and path.stem in PACKAGES
            and path.resolve(strict=True) == path and live.sha(path) == PACKAGES[path.stem])
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        require(len(names)==477 and names==sorted(set(names))
                and len(set(k.casefold() for k in names)) == len(names)
                and all(re.fullmatch(r'[A-Za-z0-9_+ .\-/]+', k) and not k.startswith('/')
                        and not set(k.split('/')) & {'', '.', '..'} for k in names))
        files = {key:hashlib.sha256(z.read(key)).hexdigest() for key in names}
        require('win4-'+hashlib.sha256(live.encode(files)).hexdigest()[:16] == path.stem)
        folders = {str(parent).replace('\\','/')+'/' for k in names
                   for parent in Path(k).parents if parent!=Path('.')}
        manifest = sorted(list(folders)+[k+' '+v.upper() for k,v in files.items()])
        digest = hashlib.sha256('\n'.join(manifest).encode('ascii')).hexdigest()
        return dict(package=path.stem, sha256=PACKAGES[path.stem], manifest=digest,
                    files=len(files), total_bytes=path.stat().st_size+sum(e.file_size for e in z.infolist()))


# Enumerate one level at a time. Check every node before descending into a
# directory. Work with the validated full paths only, never recursive delete.
_VERIFY = r"""
$bin=Join-Path $root 'BINNAME'
$zip="$bin.zip"
function Test-FolderEntry($entry) {
 if ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint) {throw 'redirect'}
}
foreach ($p in @((Split-Path -Parent $root),$root,$bin,$zip)) {
 $i=Get-Item -LiteralPath $p -Force
 Test-FolderEntry $i
 if ($i.FullName -cne $p) {throw 'path'}
}
if ((Get-FileHash -LiteralPath $zip).Hash -ne 'ZIPHASH'){throw 'package'}
$todo=[Collections.Generic.List[string]]::new()
$todo.Add($bin)
$files=[Collections.Generic.List[string]]::new()
$rows=[Collections.Generic.List[string]]::new()
$h=[Security.Cryptography.SHA256]::Create()
try {
 for ($j=0;$j -lt $todo.Count;$j++){
  foreach ($item in (Get-ChildItem -LiteralPath $todo[$j] -Force)){
   Test-FolderEntry $item
   $p=$item.FullName
   if (!$p.StartsWith("$bin\",[StringComparison]::Ordinal)){throw 'outside'}
   $n=$p.Substring($bin.Length+1).Replace('\','/')
   if ($item.PSIsContainer){$todo.Add($p);$rows.Add($n+'/');continue}
   $stream=$item.OpenRead()
   try{$value=[BitConverter]::ToString($h.ComputeHash($stream)).Replace('-','')}
   finally{$stream.Dispose()}
   $rows.Add($n+' '+$value)
   $files.Add($p)
  }
 }
 $rows.Sort([StringComparer]::Ordinal)
 $data=[Text.Encoding]::UTF8.GetBytes(($rows -join [char]10))
 if ([BitConverter]::ToString($h.ComputeHash($data)).Replace('-','') -ne 'FILESHA'){throw 'contents'}
}finally{$h.Dispose()}
if ($files.Count -ne 477) {throw 'count'}
if ('MODE' -eq 'retire') {
 foreach ($p in $files){Remove-Item -LiteralPath $p -ErrorAction Stop}
 $todo.Reverse()
 foreach ($p in $todo){[IO.Directory]::Delete($p,$false)}
 Remove-Item -LiteralPath $zip -ErrorAction Stop
 if ((Test-Path -LiteralPath $bin) -or (Test-Path -LiteralPath $zip)) {throw 'remaining'}
}
'confirmed'
"""


def command(row, apply):
    name=row['package']
    require(name in PACKAGES and row['sha256']==PACKAGES[name] and re.fullmatch('[0-9a-f]{64}',row['manifest']))
    return (_VERIFY.replace('BINNAME', name).replace('ZIPHASH',PACKAGES[name])
            .replace('FILESHA',row['manifest']).replace('MODE','retire' if apply else 'verify'))


def retire(vm, role, bundles, apply):
    require(role in ROLES and vm.role==role and vm.run=='live90')
    vm.ensure_idle()
    require(vm.ps(r"""
$acl=Get-Acl -LiteralPath $root
$rules=$acl.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier])
if (!$acl.AreAccessRulesProtected -or $rules.Count -ne 1 -or
    $rules[0].IdentityReference.Value -ne [Security.Principal.WindowsIdentity]::GetCurrent().User.Value -or
    $rules[0].AccessControlType -ne 'Allow' -or $rules[0].FileSystemRights -ne 'FullControl'){throw 'acl'}
'existing'
""").strip()=='existing')
    start = vm.storage()
    require(start['status']=='ok')
    if role=='V-W':
        check = vm.ps(r"""
if (Get-ScheduledTask | Where-Object TaskName -Like 'EnvelopeAcceptance-live90-*'){throw 'task'}
foreach ($item in (Get-ChildItem -LiteralPath $root -Directory | Where-Object {$_.Name -like 'win4-*' -or $_.Name -eq 'state'})){
 $acl=Get-Acl -LiteralPath $item.FullName
 if ($acl.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier]) |
     Where-Object {$_.IdentityReference.Value -eq 'S-1-5-19'}){throw 'grant'}
}
'clean'
""")
        require(check.strip()=='clean')
    checked = []
    for row in bundles[:2 if role in remote.PASSIVE else 1]:
        vm.ensure_idle()
        require(vm.ps(command(row,apply)).strip()=='confirmed')
        checked.append(row)
    vm.ensure_idle()
    end = vm.storage()
    require(end['status']=='ok')
    return dict(before=start,after=end,packages=checked,stopped=True,queue_empty=True,
                reclaimed_file_bytes=sum(k['total_bytes'] for k in checked) if apply else 0)


def execute(output, apply=False):
    import msvcrt
    output = Path(output)
    require(output.parent.resolve(strict=True)==live.lab.ROOT/'artifacts/acceptance/WIN4-20261222-AM'
            and not output.exists())
    with (live.BASE/'execution.lock').open('r+b') as lock:
        msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        require(ROOT.resolve(strict=True)==ROOT and
                live.read(ROOT/'cluster/stopped.json')['cluster_id']==live.read(ROOT/'cluster/ready.json')['cluster_id'])
        batch, restart = ROOT/'batch-WOUT01', ROOT/'batch-WCHK01'
        require(set(ROOT.glob('batch-*'))=={batch,restart,ROOT/'batch-WINIT01',ROOT/'batch-WINIT02'})
        for item in (batch,restart):
            closed=live.read(item/'closed.json')
            require(closed['queues_empty'] and closed['stopped'] and closed['audit']==live.sha(item/'after.json'))
        result = report.analyze(batch,restart)
        require(result['verified']==300 and result['restart']['unchanged'] and not result['pending_after']
                and not result['driver_failure'] and 'store_integrity' not in result['diagnostic_flags'])
        original = archive.audit_inventory(live.read(restart/'after.json'))
        require(len(original)==300 and all(r['verified_delivered'] for r in original.values()))
        bundles = [source(ROOT/(k+'.zip')) for k in PACKAGES]
        profile = live.read(live.lab.PROFILE)
        records = {}
        try:
            for role in ROLES:
                vm=remote.Remote(role,profile,ROOT)
                try:
                    if role=='V-W':
                        live.require_idle_windows(ROOT,vm)
                    records[role]=retire(vm,role,bundles,apply)
                finally:
                    vm.close()
        except Exception as error:
            live.write_new(output,dict(ok=False,apply=apply,checked=records,stopped_at=role,reason=type(error).__name__))
            raise
        live.write_new(output,dict(ok=True,apply=apply,checked=records,verified=300,
            local_packages_retained=all(source(ROOT/(b['package']+'.zip'))==b for b in bundles)))


if __name__=='__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', required=True, type=Path)
    parser.add_argument('--retire',action='store_true')
    args = parser.parse_args()
    execute(args.out,args.retire)
