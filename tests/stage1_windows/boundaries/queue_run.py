"""Keep the workday LG gate, Motorola FIFO and VM/host checks intact."""
import sys,os,time,subprocess as sp
from pathlib import Path
here=Path(__file__).resolve().parent
sys.path.insert(0,str(here.parent/'finish'))
import resume_recovery as gate
from resume_recovery import idle,queue,live,require,ROOT
work=Path(sys.argv[1]).resolve(strict=True)
out=Path(sys.argv[2]).resolve(strict=True)
idx=int(sys.argv[3])
require(302140<=idx<=302399 and out.is_relative_to(ROOT/'artifacts/acceptance'),'lab only')
gate.APP='com.iamlouis.envelope.edge21'
gate.OUT=out
gate.WORK=work
probe='--probe' in sys.argv[4:]
dest=out/(('probe' if probe else 'run')+str(idx))
require(not dest.exists() and not dest.with_suffix('.log').exists(),'fresh batch')
require((work/'phone/build/app/outputs/flutter-apk/app-profile.apk').is_file(),'missing android')
require((work/'win/worker/envelope_ffi.dll').is_file(),'missing windows')
idle(idx,True)
live.assert_slot(1800)
require(not any(t.get('role')=='envelope' for t in queue('status')['queue']),'existing ticket')
offer=queue('wait','envelope','--minutes','30')
require(offer.get('result')=='offered','queue')
token=offer['token']
require(queue('begin','envelope',token).get('result')=='active','not active')
print('active',offer['ticket'],flush=True)
try:
    live.assert_slot(1800)
    env=dict(os.environ,ENVELOPE_HA_FFI_LIBRARY=str(work/'win/worker/envelope_ffi.dll'),
        PYTHONUTF8='1',DOTNET_DISABLE_GUI_ERRORS='1',DOTNET_GCHeapHardLimit='180000000')
    extra=['--probe'] if probe else []
    if probe and (out/'previous.json').is_file():
        previous=gate.lab.read(out/'previous.json')
        require(previous['frozen']['apk'] in {'b37eb39d1f0a552ea1c829dfb51f2d2d33607b46e844e12a6d9b98a645ca6c0d',
                '1211e0704c852a1988b5d00d8fca90a83559c0bd2dd269d14ed3020ec41b76f7'},'previous candidate')
        extra+=['--previous',previous['frozen']['apk']]
    with dest.with_suffix('.log').open('xb') as log:
        code=sp.call([sys.executable,'-B',str(here/'boundary.py'),str(work),str(dest),'W','normal','--vm',str(idx),
                      *extra],env=env,cwd=ROOT,stdout=log,stderr=sp.STDOUT,creationflags=sp.CREATE_NO_WINDOW)
finally:
    for i in range(3):
        try:
            idle(idx,False)
            break
        except Exception:
            if i==2:raise
            time.sleep(4)
    require(queue('finish','envelope',token).get('result')=='released','release')
    print('released',offer['ticket'],flush=True)
sys.exit(code)

