"""One local, queued resumption per invocation. Never installs an app or touches normal accounts."""
import argparse
import hashlib
import json
import msvcrt
import os
from pathlib import Path
import subprocess as sp
import sys
import time

import psutil

ROOT=Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT))
from scripts import acceptance_live as live, acceptance_lab as lab, acceptance_live_space as space
HERE=Path(__file__).resolve().parent
OUT=ROOT/'artifacts/acceptance/Recovery-20261230-1657/retry'
WORK=Path(os.environ['LOCALAPPDATA'])/'Temp/Envelope-D7-301705'
MOTO=Path('D:/local-pc/moto-queue/moto.py')
APP='com.iamlouis.envelope.ab07'
PROGRAMS={'busy':('resilience_fixed.py','resilience_review.py'),
          'groups':('reconnect_group.py','reconnect_group_review.py')}


def require(ok,why):
    if not ok:raise RuntimeError(why)


def queue(*args):
    p=sp.run([sys.executable,'-B',str(MOTO),*args],capture_output=True,creationflags=sp.CREATE_NO_WINDOW)
    require(p.returncode==0,'queue '+args[0]+' did not complete')
    return json.loads(p.stdout.splitlines()[-1])


def idle(vmno,initial):
    profile=lab.read(lab.PROFILE)
    with (live.BASE/'execution.lock').open('rb') as f:
        msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
        if initial:live.assert_slot(1800)
        vm=live.VM(profile,'live'+str(vmno))
        try:
            live.require_idle_windows(OUT,vm)
            require(vm.ps("""@(Get-CimInstance Win32_Process -Filter "Name='dotnet.exe'" |
               Where-Object {$_.CommandLine -like '*Envelope.Windows.Acceptance.dll*'}).Count""").strip()=='0','vm busy')
            for p in psutil.process_iter(['name','cmdline']):
                if (p.info['name'] or '').lower()=='dotnet.exe':
                    require(not any('Envelope.Windows.Acceptance.dll' in s for s in p.info['cmdline'] or []),'host busy')
            if initial:
                require(vm.ps('Test-Path $root').strip()=='False','VM identifier reused')
                require(space.vm_reading(vm)['margin_bytes']>352*1024**2,'vm space')
            else:
                for device in live.PHONES:
                    live.guard_phone(profile,device,60)
                    require(not live.adb(profile,device,'shell','pidof '+APP+' || true').strip(),'mobile worker')
        finally:vm.close()
    if initial:
        cpu=[psutil.cpu_percent(2) for _ in range(4)]
        require(max(cpu)<85,'wait for lower CPU')


def verify_inputs():
    sha=lambda p:hashlib.sha256(p.read_bytes()).hexdigest()
    frozen=lab.read(OUT/'freeze.json')
    for name,digest in frozen['source'].items():
        require(sha(ROOT/name)==digest,'source drift '+name)
    for name,digest in frozen['files'].items():
        require(sha(WORK/'win/worker'/name)==digest,'worker drift')
    require(sha(WORK/'phone/build/app/outputs/flutter-apk/app-profile.apk')==frozen['apk'],'app drift')
    for name,digest in lab.read(OUT/'resume-inputs.json').items():
        require(sha(HERE/name)==digest,'review controller '+name)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('case',choices=PROGRAMS)
    parser.add_argument('number',type=int)
    parser.add_argument('--check-only',action='store_true')
    arg=parser.parse_args()
    require(301710<=arg.number<=301999,'unused VM number')
    verify_inputs()
    if arg.check_only:
        print('inputs verified, no device calls')
        return
    runner,review=PROGRAMS[arg.case]
    dest=OUT/(arg.case+'_'+str(arg.number))
    require(not dest.exists() and not dest.with_suffix('.log').exists(),'existing evidence')
    for done in OUT.glob(arg.case+'_*/verified.json'):
        require(not lab.read(done)['real'],'successful batch already recorded')
    idle(arg.number,True)
    require(not any(t.get('role')=='envelope' for t in queue('status')['queue']),'Envelope ticket already exists')
    live.assert_slot(1800)
    offer=queue('wait','envelope','--minutes','30')
    require(offer.get('result')=='offered','no offer')
    token=offer['token']
    print('ticket',offer['ticket'],flush=True)
    require(queue('begin','envelope',token).get('result')=='active','handoff')
    started=False
    env=dict(os.environ,ENVELOPE_HA_FFI_LIBRARY=str(WORK/'win/worker/envelope_ffi.dll'),
        PYTHONUTF8='1',DOTNET_DISABLE_GUI_ERRORS='1',DOTNET_GCHeapHardLimit='180000000')
    try:
        live.assert_slot(1800)
        verify_inputs()
        with dest.with_suffix('.log').open('xb') as log:
            started=True
            code=sp.call([sys.executable,'-B',str(HERE/runner),str(WORK),str(dest),'--vm',str(arg.number)],
                         env=env,cwd=ROOT,stdout=log,stderr=sp.STDOUT,creationflags=sp.CREATE_NO_WINDOW)
    finally:
        if started:
            for attempt in range(3):
                try:
                    idle(arg.number,False)
                    break
                except Exception:
                    if attempt==2:raise
                    time.sleep(4)
        require(queue('finish','envelope',token).get('result')=='released','release')
        print('released',offer['ticket'],flush=True)
    require(code==0,'check local run log before another batch')
    sp.run([sys.executable,'-B',str(HERE/review),str(dest),env['ENVELOPE_HA_FFI_LIBRARY']],
           cwd=ROOT,env=env,check=True,creationflags=sp.CREATE_NO_WINDOW)


if __name__=='__main__':main()
