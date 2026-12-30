"""Verify release packaging independently of the UI, preserve no application data."""
import hashlib,json,re,subprocess,sys,zipfile
from pathlib import Path
out,apk,archive,tools,llvm,android,lab=map(Path,sys.argv[1:8])
def sha(data):return hashlib.sha256(data).hexdigest()
def file(p):return sha(p.read_bytes())
def run(*a):return subprocess.check_output(a,encoding='utf8',errors='replace')
def check(ok,what):
    if not ok:raise RuntimeError(what)
def read(p):return p.read_text('utf8')
versions=json.loads(read(out/'versions.json'))
a,w=versions['Android'],versions['Windows']
check(a['BuildTimestamp']==w['BuildTimestamp'],'timestamp')
signer='d2a659b5426f12cc5ca39f85b00ebe3e008f6d74cf9b08bee22a673eb5779761'
check('certificate SHA-256 digest: '+signer in run(tools/'apksigner.bat','verify','--print-certs',apk),'signature')
badges=run(tools/'aapt.exe','dump','badging',apk)
check(a['AppVersion'] in badges.splitlines()[0] and str(a['AndroidVersionCode']) in badges.splitlines()[0] and 'application-debuggable' not in badges,'version')
config,=[p for p in (android/'build/app/generated').rglob('BuildConfig.java') if 'release' in p.parts]
for field in ('DEBUG','ENVELOPE_ADB_BRIDGE','ENVELOPE_PRIVATE_LAB'):
    check('boolean '+field+' = false;' in read(config),field)
arm,=[p for p in (android/'build/app/intermediates/stripped_native_libs/release').rglob('libenvelope_ffi.so') if p.parent.name=='arm64-v8a']
folder=archive.with_suffix('')
exports=sorted(re.findall('Name: (envelope_\\w+)',run(llvm/'llvm-readobj.exe','--coff-exports',folder/'envelope_ffi.dll')))
check(len(exports)==25 and exports==sorted(re.findall(r'\b(envelope_\w+)',run(llvm/'llvm-nm.exe','-D','--defined-only',arm))),'shared API')
with zipfile.ZipFile(apk) as z,zipfile.ZipFile(archive) as desktop:
    libs=[n for n in z.namelist() if n.endswith('/libenvelope_ffi.so')]
    check(libs==['lib/arm64-v8a/libenvelope_ffi.so'] and sha(z.read(libs[0]))==file(arm)==file(lab/'stripped.so'),'arm64')
    trust=desktop.read('envelope-ha.json')
    check(z.read('assets/flutter_assets/assets/relay/ha-bootstrap.json')==trust,'trust')
    inventory={n:sha(desktop.read(n)) for n in desktop.namelist() if not n.endswith('/')}
    check(set(inventory)=={p.relative_to(folder).as_posix() for p in folder.rglob('*') if p.is_file()},'inventory')
    check(all(file(folder/name)==digest for name,digest in inventory.items()),'desktop files')
    for name in ('coreclr.dll','hostfxr.dll','PresentationCore.dll','Envelope.Windows.exe','Envelope.Windows.Core.dll','Envelope.Windows.dll','envelope_ffi.dll'):
        check(name in inventory,name)
for d in ['U-A','V-A']:
    row,=[json.loads(s[4:]) for s in read(out/'install.log').splitlines() if s.startswith(d+' ')]
    check(row['apk']==file(apk) and row['installed'] and a['AppVersion'] in row['version'],'installed '+d)
check(file(archive) in read(out/'windows.log').lower() and file(archive) in read(out/'vm-310048.log'),'archive digest')
with (out/'release-check.json').open('x',encoding='utf8') as f:
    json.dump(dict(versions=versions,apk=file(apk),signer=signer,zip=file(archive),native=file(arm),bootstrap=sha(trust),
        android_release_flags_disabled=True,abi='arm64-v8a',exports=exports,windows=inventory),f,indent=2)
print('release checked',len(inventory),'desktop files',len(exports),'exports')

