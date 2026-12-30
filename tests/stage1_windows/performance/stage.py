"""Assemble only the control plane for a new N3 fixture, without old device state."""
import sys,os,shutil,json,hashlib,zipfile
from pathlib import Path

repo=Path(__file__).resolve().parents[3]
base=Path(os.environ['LOCALAPPDATA'])/'EnvelopeAcceptance'
number=sys.argv[4]
if number not in ['12','13','14','15','16']:raise ValueError('unknown run')
run='live'+number
version={'14':'v32','16':'v33'}.get(number,'v31')
stage=repo/('.local-secrets/perf-'+run)
work=Path(sys.argv[1]).resolve(strict=True)
out=Path(sys.argv[2]).resolve(strict=True)
native=Path(sys.argv[3]).resolve(strict=True)
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def copy(src,p):
    p.parent.mkdir(parents=True,exist_ok=True)
    with src.open('rb') as f,p.open('xb') as g:shutil.copyfileobj(f,g)
    assert sha(src)==sha(p)
def patch(p,old,new):
    s=p.read_text('utf8')
    if not s.count(old):raise ValueError(old)
    p.write_text(s.replace(old,new),encoding='utf8')
apk=work/'phone/build/app/outputs/flutter-apk/app-profile.apk'
dll=base/('windows-live-'+version)/'envelope_ffi.dll'
fixture,=(native/'win/rust/release/deps').glob('ha_runtime-*.exe')
assert __debug__ and not (base/run).exists() and not (base/('cargo-d6-'+run)).exists()
assert sha(dll)==sha(native/'win/worker/envelope_ffi.dll')
with zipfile.ZipFile(apk) as z:
    assert hashlib.sha256(z.read('lib/arm64-v8a/libenvelope_ffi.so')).hexdigest()==sha(native/'stripped.so')
stage.mkdir()
for p in (repo/'scripts').glob('acceptance*.py'):copy(p,stage/'scripts'/p.name)
for rel in ['target/tools/etcd-v3.6.14-windows-amd64/etcd.exe','target/tools/protoc/bin/protoc.exe',
            'Cargo.lock','apps/envelope-server/tests/support/acceptance_fixture.rs','scripts/start-acceptance-cluster.ps1']:
    copy(repo/rel,stage/rel)
(stage/'.local-secrets').mkdir()
copy(dll,stage/'target/release/envelope_ffi.dll')
copy(fixture,base/('cargo-d6-'+run)/'release/deps'/fixture.name)
patch(stage/'scripts/acceptance_lab.py', "PROFILE = ROOT /", "PROFILE = ROOT.parents[1] /")
live=stage/'scripts/acceptance_live.py'
patch(live,"'live09': 'com.iamlouis.envelope.lab9',",f"'{run}': 'com.iamlouis.envelope.lab{number}',")
patch(live,"'live09', 'live90'",f"'{run}', 'live90'")
patch(live,"    adb(profile, d, 'shell', 'input', 'keyevent', 'KEYCODE_WAKEUP')","    # The isolated lab Activity requests screen-on without sending input.")
if number=='15':
    anchor='                outage.recover(before, plan)'
    patch(live,anchor,anchor+"""
                if offline == 'V-A':
                    step = 'render'
                    ensure_slot()
                    guard_phone(profile,offline,150)
                    sweep=worker(profile,root,vm,offline,'sweep')
                    write_new(path/'viewport.json',sweep)
                    print('remaining not visible',sweep['awaiting_visible'],flush=True)""")
ps=stage/'scripts/start-acceptance-cluster.ps1'
patch(ps,"'live09','live90'",f"'{run}','live90'")
patch(ps,"'cargo-stage1-v2'",f"'cargo-d6-{run}'")
for name in ('acceptance_live.py','acceptance_lab.py'):
    compile((stage/'scripts'/name).read_bytes(),name,'exec')
assets=dict(apk=sha(apk),fixture=sha(fixture),native=sha(dll),
    controller={p.name:sha(p) for p in (stage/'scripts').glob('*')},
    binary={p.relative_to(base/('windows-live-'+version)).as_posix():sha(p) for p in (base/('windows-live-'+version)).rglob('*') if p.is_file()})
with (out/'freeze.json').open('x') as f:json.dump(assets,f,indent=2)
print(len(assets['binary']),assets['apk'],assets['fixture'])
