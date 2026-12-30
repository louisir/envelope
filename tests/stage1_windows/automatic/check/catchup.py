"""Replay D4 U-W recovery on the already preflighted D7 binaries."""
import os
from pathlib import Path
import psutil
import subprocess
import sys
import time

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent))
from auto import s, require, write_new
sys.path.insert(0,str(HERE.parents[1]/'backlog'))
from backlog import BacklogBatch


class Catchup(BacklogBatch):
    def scenario(self):
        self.absent=['U-W']
        self.count=100 if self.vm else 2
        self.extra=10 if self.vm else 1
        self.md18=None
        self.manual=self.restart=False
        super().scenario()

    def restore(self,d):
        require(d=='U-W','offline actor')
        lab,=[p for p in psutil.Process().children() if p.name().startswith('ha_runtime-')
              and 'tcp_interop::host' in p.cmdline()]
        children=[p for p in lab.children() if p.name().lower()=='etcd.exe' and
                  Path(p.exe()).resolve()==s.run.ROOT/'target/tools/etcd-v3.6.14-windows-amd64/etcd.exe']
        candidates=lab.cpu_affinity()
        require(len(children)==3 and len(candidates)>=8,'isolated stress scope')
        core=candidates[-1]
        for proc in [lab,*children]:
            proc.cpu_affinity([core])
            require(proc.cpu_affinity()==[core],'pin')
        args=[sys.executable,'-B','-c',
              'import psutil,sys,time;psutil.Process().cpu_affinity([int(sys.argv[1])]);'
              'end=time.monotonic()+200\nwhile time.monotonic()<end: pass',str(core)]
        with subprocess.Popen(args,creationflags=subprocess.CREATE_NO_WINDOW|subprocess.IDLE_PRIORITY_CLASS,
                              stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL) as load:
            try:
                time.sleep(.5)
                psutil.cpu_percent(percpu=True)
                start=time.monotonic()
                super().restore(d)
                usage=psutil.cpu_percent(percpu=True)
                require(load.poll() is None,'load stopped')
                write_new(self.out/'pressure.json',dict(core=core,logical=len(usage),busy=usage[core],
                          seconds=time.monotonic()-start,host=sum(usage)/len(usage)))
            finally:
                if load.poll() is None:load.terminate()
                load.wait(timeout=5)


def write_manifest(path,data):
    if path.name=='candidate.json':
        data=dict(data,manifest=True,offline=['U-W'],md18=None,
                  extra={str(p.relative_to(s.run.ROOT)):s.sha(p) for p in
                     (HERE/'catchup.py',HERE.parents[1]/'backlog/backlog.py',HERE.parents[1]/'backlog/check/verify.py')})
    write_new(path,data)


if __name__=='__main__':
    frozen=s.lab.read(Path(sys.argv[2]).resolve().parent/'freeze.json')
    # The existing freeze covers the D7 client, relay, source and controller.
    # D4 driver and verifier are separately identified before device deployment.
    sources=[s.run.ROOT/p for p in frozen['source']]
    require(all(p.is_file() and p.resolve().is_relative_to(s.run.ROOT) for p in sources),'frozen inputs')
    s.write_new=write_manifest
    os.environ.pop('ENVELOPE_D4_BACKLOG',None)
    os.environ['ENVELOPE_D7_TEST']='lost'
    s.main(Catchup,sources,security=True)
