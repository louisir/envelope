"""Workday-safe, queued inventory of the two registered phones. No Activity launch."""
from pathlib import Path
import sys,os,msvcrt,json,hashlib,re
sys.path.insert(0,str(Path(__file__).resolve().parent.parent/'finish'))
from resume_recovery import queue,live,require,lab,ROOT
APP='com.iamlouis.envelope'

def inventory(profile,d):
    hp=live.guard_phone(profile,d,200)
    def shell(s):return live.adb(profile,d,'shell',s).decode().strip()
    info=dict(model=hp['model'],api=hp['api'],abi=hp['abi'],active=bool(shell('pidof '+APP+' || true')))
    info['installed']='package:'+APP in shell('pm list packages '+APP).splitlines()
    if info['installed']:
        path=shell('pm path '+APP).splitlines()[0]
        require(re.fullmatch('package:/data/app/[A-Za-z0-9=_~./+-]+/base.apk',path) and APP in path and '..' not in path,'package path')
        info['apk']=shell('sha256sum '+path[8:]).split()[0]
        info['version']=shell('dumpsys package '+APP+' | grep -m 1 versionName= || true')
    return info

def run(job):
    profile=lab.read(lab.PROFILE)
    live.assert_slot(1800)
    require(not any(t.get('role')=='envelope' for t in queue('status')['queue']),'active ticket')
    offer=queue('wait','envelope','--minutes','30')
    require(offer.get('result')=='offered','queue')
    token=offer['token']
    require(queue('begin','envelope',token).get('result')=='active','queue handoff')
    print('active',offer['ticket'],flush=True)
    try:
        with (live.BASE/'execution.lock').open('rb') as lock:
            msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
            for device in live.PHONES:job(profile,device)
    finally:
        require(queue('finish','envelope',token).get('result')=='released','release')
        print('released',offer['ticket'],flush=True)

if __name__=='__main__':
    run(lambda p,d:print(d,json.dumps(inventory(p,d)),flush=True))

