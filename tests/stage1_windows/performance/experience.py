"""D6 local-history measurement, after a verified lab14 LAN run.

Requires an active envelope lease and the same private identities and binaries.
Controllers capture elapsed durations, never type, click or display a PC window.
"""
import argparse
from contextlib import ExitStack
from pathlib import Path
import json
import msvcrt
import os
import re
import subprocess
import sys
import time
import uuid

import psutil

HERE=Path(__file__).resolve().parent
ROOT=HERE.parents[2]
STAGE=ROOT/'.local-secrets/perf-live14'
sys.path.insert(0,str(STAGE/'scripts'))
import acceptance_live as lab

lab.APP=lab.LAB_PACKAGES['live14']
lab.ACTIVITY=lab.APP+'/com.iamlouis.envelope.MainActivity'
root=lab.BASE/'live14'
binary=lab.BASE/'windows-live-v32'
profile=lab.read(lab.lab.PROFILE)


def require(ok, message):
    if not ok:
        raise ValueError(message)


def local_size(path):
    return sum(p.stat().st_size for p in path.rglob('*') if p.is_file())


def local_pc(trial, fill):
    state=lab.local_state(root)
    phase=state/('fill10000' if fill else 'measure10000')
    reply=state/'out'/('filled.json' if fill else 'bench.json')
    require(not reply.exists(),'stale local result')
    if not phase.exists(): phase.touch(exist_ok=False)
    start=time.monotonic_ns()
    proc=lab.windows_local(root,binary)
    try:
        while not reply.exists() and proc.poll() is None and time.monotonic_ns()-start<80_000_000_000:
            time.sleep(.008)
        elapsed=(time.monotonic_ns()-start+999)//1000
        require(proc.wait(timeout=15)==0,'local worker')
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=10)
    record=lab.read(reply)
    reply.rename(state/('bench-'+trial+'.json'))
    if fill:phase.rename(state/('filled-'+trial))
    return dict(record,interactive_us=elapsed,profile_bytes=local_size(state/'local'))


def vm_pc(vm,trial,fill):
    script=(HERE/'desktop.ps1').read_text('utf8')
    for k,v in [('BINNAME',vm.bin),('RUNID',trial),('LABHOST',lab.HOST),
                ('PHASE','fill10000' if fill else 'measure10000'),('RESULT','filled' if fill else 'bench')]:
        script=script.replace(k,v)
    elapsed=vm.ps(script,timeout=130).strip()
    match=re.fullmatch(r'elapsed=(\d+) size=(\d+)',elapsed)
    require(match,'remote result')
    result=json.loads(vm.get('relay-'+trial+'/result.json'))
    return dict(result,interactive_us=int(match[1]),profile_bytes=int(match[2]))


def phone(device,trial,fill,folder):
    def private(cmd,**kw):
        return lab.private(profile,device,cmd,**kw)
    def adb(cmd):
        return lab.adb(profile,device,'shell',cmd).decode().strip()
    lab.check_bootstrap(profile,root,device)
    lab.guard_phone(profile,device,180)
    require(not adb('pidof '+lab.APP+' || true'),'busy phone')
    battery=int(adb('dumpsys battery | grep -m 1 "level:"').split(':')[1])
    flag='fill10000' if fill else 'measure10000'
    private('cd files/lab && test ! -e interactive.json && touch '+flag)
    try:
        lab.launch_phone(profile,device,folder)
        started=lab.read(folder/(device+'-launch.json'))['host_mono_ms']
        if fill:
            offset=lab.measure(profile,root,None,device)['offset']
            rec=lab.worker(profile,root,None,device,'load',offset=offset)
            require(rec['local_total']==10000,'phone history not filled')
            private('cd files/lab && mv fill10000 filled-'+trial)
            return dict(ok=True,count=rec['local_total'],battery=battery)
        ready=json.loads(private('cd files/lab && n=0; while [ "$n" -lt 600 ]; do '
                  'if test -f interactive.json; then cat interactive.json; exit; fi; '
                  'sleep 0.025 || exit 1; n=$((n+1)); done; exit 2',timeout=35))
        elapsed=(time.monotonic_ns()+999)//1000-started*1000
        rec=lab.worker(profile,root,None,device,'bench')
        require(rec['session']==ready['session'] and ready['rows']==10000 and rec['chat_rows']==100,'stale result')
        private('cd files/lab && mv interactive.json interactive-'+trial+'.json')
        size=int(private('du -sk databases').split()[0])*1024
        pid=adb('pidof '+lab.APP)
        require(pid.isdecimal(),'phone PID')
        ticks=private('cat /proc/'+pid+'/stat').decode().rsplit(')',1)[1].split()
        result={k:rec[k] for k in ('session','first','second','rows','open_us','page_us','rss','ok')}
        return dict(result,interactive_us=elapsed,db_bytes=size,battery=battery,cpu_ticks=int(ticks[11])+int(ticks[12]))
    finally:
        lab.adb(profile,device,'shell','am','force-stop',lab.APP,timeout=10)
        require(not adb('pidof '+lab.APP+' || true'),'phone exit')


def one(vm,path,index):
    trial=uuid.uuid4().hex
    folder=path/f'{index:02}'
    folder.mkdir()
    fill=index==0
    def action(d):
        if d=='U-W':
            r=local_pc(trial,fill)
        elif d=='V-W':
            r=vm_pc(vm,trial,fill)
        else:
            r=phone(d,trial,fill,folder)
        require(r.get('ok') is True,'bad completion')
        lab.write_new(folder/(d+'.json'),r)
        if fill:require(r['count']==10000,'history size')
        else:
            size=50 if d in lab.PHONES else 100
            require(r['rows']==10000 and r['first']==size and r['second']==size*2 and r['session'],'history')
        return r
    lab.require_idle_windows(root,vm)
    psutil.cpu_percent(None)
    result=lab.parallel(action,lab.LABELS)
    lab.write_new(folder/'finished.json',dict(cpu=psutil.cpu_percent(None),at=time.time_ns()))
    print(index,{d:r.get('interactive_us',0)//1000 for d,r in result.items()},flush=True)
    return result

def measure(out):
    lab.assert_slot(1800)
    base=out.parent
    f=lab.read(base/'freeze.json')
    require(all(lab.sha(binary/k)==v for k,v in f['binary'].items()),'binary change')
    require(all(lab.sha(STAGE/'scripts'/k)==v for k,v in f['controller'].items()),'controller change')
    require(not out.exists() and out.is_relative_to(ROOT/'artifacts/acceptance'),'fresh output')
    out.mkdir()
    with ExitStack() as stack:
        lock=stack.enter_context((lab.BASE/'execution.lock').open('rb'))
        msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        vm=lab.VM(profile,root.name)
        stack.callback(vm.close)
        lab.require_fixture_lifetime(root,1800)
        lab.require_idle_windows(root,vm)
        space=lab.SpaceGuard(lab,profile,root,out,vm,True)
        space.check('preflight',seconds=1800)
        lab.check_cluster(root)
        before=lab.audit(root,out/'before.json')
        require(before['observed_deliveries_verified'] and not before['replicas']['S1']['unresolved'],'backlog')
        vm.deploy(root,binary)
        for d in lab.PHONES:
            lab.check_network(profile,d,1800)
            path=lab.adb(profile,d,'shell','pm path '+lab.APP).decode().strip()
            require(path.startswith('package:/data/app/') and lab.APP in path and
                    lab.adb(profile,d,'shell','sha256sum '+path[8:]).decode().split()[0]==f['apk'],'app changed')
            require(not lab.adb(profile,d,'shell','pidof '+lab.APP+' || true').strip(),'app busy')
        bridge=lab.start_link(root,[lab.VM_HOST,*lab.PHONE_IPS])
        stack.callback(lab.stop_link,root,bridge)
        token=uuid.uuid4().hex
        marker=root/('watch-'+token)
        watch=subprocess.Popen([sys.executable,'-B',str(STAGE/'scripts/acceptance_live.py'),root.name,
                   '--watchdog',token,'--seconds','1730'],creationflags=lab.FLAGS,stdin=subprocess.DEVNULL,
                   stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        def finish():
            lab.write_new(out/'phones-stopped.json',lab.stop_phones(profile))
            marker.with_suffix('.closed').touch(exist_ok=False)
            watch.wait(timeout=25)
        stack.callback(finish)
        for _ in range(80):
            if marker.with_suffix('.ready').exists():break
            time.sleep(.1)
        require(marker.with_suffix('.ready').exists(),'watchdog')
        deadline=time.monotonic()+1620
        for index in range(31):
            lab.assert_slot(150)
            require(bridge.poll() is None and watch.poll() is None and time.monotonic()<deadline,'interrupted')
            for d in lab.PHONES:
                lab.check_network(profile,d,150)
            space.check('send')
            one(vm,out,index)
        space.check('finish',force=True)
        lab.require_idle_windows(root,vm)
        after=lab.audit(root,out/'after.json',out/'before.json',0)
        require(after['aligned'] and not any(after[k] for k in ('added','removed','changed','regressions')),'new business')
    lab.write_new(out/'retired.json',dict(at=time.time_ns(),vm=True,phones=list(lab.PHONES)))


if __name__=='__main__':
    arg=argparse.ArgumentParser()
    arg.add_argument('out',type=Path)
    args=arg.parse_args()
    measure(args.out.resolve())

