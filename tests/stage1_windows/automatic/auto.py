"""Four independent archives under contention on just one lab CPU."""
import os
import sys
import subprocess
import time
from pathlib import Path
import psutil

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent/'history'))
from history import HistoryBatch, s, require, write_new

s.APP=s.live.APP=s.mixed.APP='com.iamlouis.envelope.ab07'
s.mixed.COMPONENT=s.APP+'/com.iamlouis.envelope.Net01'


class Automatic(HistoryBatch):
    def call(self,d,op,**data):
        if op=='archive':
            data['automatic']=True
        r=super().call(d,op,**data)
        if op=='archive':
            require(r['auto'] and r['retained']==1,'automatic archive')
        return r

    def scenario(self):
        # Restrict only our just-started private relay and its own three
        # etcd children. A single idle-priority worker occupies unused slices.
        lab,=[p for p in psutil.Process().children() if p.name().startswith('ha_runtime-')
              and 'tcp_interop::host' in p.cmdline()]
        children=[p for p in lab.children() if p.name().lower()=='etcd.exe' and
                  Path(p.exe()).resolve()==s.run.ROOT/'target/tools/etcd-v3.6.14-windows-amd64/etcd.exe']
        require(len(children)==3 and all(p.name()=='etcd.exe' for p in children),'private etcd')
        candidates=lab.cpu_affinity()
        require(len(candidates)>=8,'shared host headroom')
        core=candidates[-1]
        for p in [lab,*children]:
            p.cpu_affinity([core])
            require(p.cpu_affinity()==[core],'pin')
        args=[sys.executable,'-B','-c',
              'import time,sys,psutil;psutil.Process().cpu_affinity([int(sys.argv[1])]);'
              'end=time.monotonic()+500\nwhile time.monotonic()<end: pass',str(core)]
        with subprocess.Popen(args,creationflags=subprocess.CREATE_NO_WINDOW|subprocess.IDLE_PRIORITY_CLASS,
                              stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL) as load:
            try:
                psutil.cpu_percent(percpu=True)
                start=time.monotonic()
                super().scenario()
                usage=psutil.cpu_percent(percpu=True)
                require(load.poll() is None,'load stopped')
                write_new(self.out/'pressure.json',dict(core=core,logical=len(usage),busy=usage[core],
                          seconds=time.monotonic()-start,host=sum(usage)/len(usage)))
            finally:
                if load.poll() is None: load.terminate()
                load.wait(timeout=5)


if __name__=='__main__':
    os.environ['ENVELOPE_D7_TEST']='lost'
    root=s.run.ROOT
    sources=[p for folder in (HERE,HERE.parent/'history') for p in folder.iterdir()
             if p.suffix in ('.py','.cs','.dart')]
    sources += [HERE.parent/'files/storage.dart',root/'apps/envelope_windows/Envelope.Windows/Services/EnvelopeUiService.cs',
                root/'apps/envelope_app/android/app/src/main/kotlin/com/iamlouis/envelope/MainActivity.kt']
    sources += [root/'apps/envelope_app/lib'/name for name in ('main.dart','android_secure_store.dart','device_files.dart',
                'android_db_store.dart','android_multi_device.dart','android_relay_ha_store.dart')]
    sources += [root/'apps/envelope_windows/Envelope.Windows.Core/Application'/('EnvelopeClientEngine.'+name+'cs')
                for name in ('','Files.','DeviceFiles.','MultiDevice.')]
    sources += [root/'apps/envelope-server/src/ha'/name for name in ('control.rs','coordinator.rs')]
    s.main(Automatic,sources,security=True)
