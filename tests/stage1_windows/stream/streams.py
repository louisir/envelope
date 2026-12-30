"""Offline A<->W stream instrumentation. Only encrypted test media crosses USB."""
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

HERE=Path(__file__).resolve().parent
F=HERE.parent/'files'
sys.path.insert(0,str(F))
from files import FileBatch,g,LABELS,require
from groups import live,space,write_new
MIB=1024**2


class Measured(g.GroupPhone):
    def sample(self,start):
        d=self.device
        p=self.batch.profile
        live.guard_phone(p,d,120)
        def shell(cmd):return live.adb(p,d,'shell',cmd,timeout=8).decode('ascii')
        pid=shell('pidof '+g.APP+' || true').strip()
        require(pid.isdigit(),'pid')
        key,rss,cpu=shell('ps -p '+pid+' -o PID,RSS,TIME').splitlines()[1].split()
        require(key==pid==shell('pidof '+g.APP+' || true').strip(),'worker')
        sec=sum(v*60**i for i,v in enumerate(reversed(list(map(int,cpu.split(':'))))))
        disk=space.phone_reading(shell('df -k /data').encode(),d)
        require(disk['margin_bytes']>256*MIB,'low storage')
        self.batch.log('usage',dict(actor=d,t=round(time.monotonic()-start,3),rssKiB=int(rss),
                                     cpuSeconds=sec,margin=disk['margin_bytes']))

    def until(self,field):
        if field!='reply' or not getattr(self.batch,'large',False):return super().until(field)
        self.events.clear()
        start=time.monotonic()
        due=start
        while time.monotonic()-start<780:
            if time.monotonic()>=due:
                self.sample(start)
                due=time.monotonic()+8
            self.read()
            for event in self.events:
                if field in event:
                    self.sample(start)
                    return event
            if self.proc.poll() is not None:break
            time.sleep(1)
        raise RuntimeError('no response '+self.role)


def carry(batch,phone,n,sealed,upload):
    """Relay only the new sealed file between fresh test roots."""
    host=batch.local/batch.names['U-W']
    require(host.resolve(strict=True).parent==batch.local.resolve(strict=True),'host path')
    src='outgoing-'+str(n)+'.envelope'
    dest='incoming-'+str(n)+'.envelope'
    local=host/(src if upload else dest)
    if upload:require(local.resolve(strict=True)==local and local.stat().st_size==sealed['wireBytes'],'source')
    if not batch.vm:
        remote=batch.local/batch.names[phone]/(dest if upload else src)
        sender,receiver=(local,remote) if upload else (remote,local)
        with sender.open('rb') as inp,receiver.open('xb') as out:shutil.copyfileobj(inp,out,MIB)
        return
    require(g.APP==live.APP=='com.iamlouis.envelope.fil05' and phone in live.PHONES,'instrument only')
    p=batch.profile
    name=batch.names[phone]
    require(re.fullmatch('[0-9a-f]{32}',name),'store')
    if not upload:require(re.fullmatch('[0-9]+-[0-9]+[.]bin',sealed['leaf']),'test media')
    directory='files/'+name+'.data'
    leaf=dest if upload else sealed['leaf']
    cmd=f'test ! -L {directory} && cd {directory} && test ! -L {leaf} && '
    cmd+=f'test ! -e {leaf} && set -C && cat > {leaf}' if upload else f'test -f {leaf} && cat {leaf}'
    live.guard_phone(p,phone,330)
    require(not live.adb(p,phone,'shell','pidof '+g.APP+' || true').strip(),'app not closed')
    live.check_phone(p,phone,330)
    # Windows adb shell may translate every LF in redirected stdout to CRLF.
    # Use binary exec transport, then require byte equality on both systems.
    with local.open('rb' if upload else 'xb') as f:
        r=subprocess.run(['adb','-s',p[phone],'exec-in' if upload else 'exec-out',
                          f"run-as {g.APP} sh -c '{cmd}'"],
            stdin=f if upload else subprocess.DEVNULL,stdout=subprocess.PIPE if upload else f,
            stderr=subprocess.PIPE,creationflags=live.FLAGS,timeout=300)
    require(r.returncode==0 and not r.stderr and not r.stdout,'carrier')
    require(local.stat().st_size==sealed['wireBytes'],'carrier length')
    import hashlib
    with local.open('rb') as srcfile:
        require(hashlib.file_digest(srcfile,'sha256').hexdigest()==sealed['wireSha'],'carrier host digest')
    live.guard_phone(p,phone,150)
    remote=live.private(p,phone,f'test ! -L {directory} && cd {directory} && test ! -L {leaf} && sha256sum {leaf}',
                        timeout=120).decode('ascii').split()
    require(remote==[sealed['wireSha'],leaf],'carrier device digest')
    live.guard_phone(p,phone,120)


class Batch(FileBatch):
    def launch(self,d,label,/,**cfg):
        if d in self.phones and cfg['mode']=='groups':return Measured(self,d,label,**cfg)
        return super().launch(d,label,**cfg)

    def scenario(self):
        n=int(os.environ['ENVELOPE_STREAM_MIB'])
        require(n in (64,256,1024),'size')
        a,b,c,d=LABELS
        # Four ordinary online 8 KiB attachments, each with a manifest and one chunk.
        pending={}
        for sender,target in [(a,c),(b,d),(c,b),(d,a)]:
            with self.opened([sender]):
                row=self.command(sender,'send5',to=[target],seed=uuid.uuid4().hex,inventory=True)
                fresh={k:v for k,v in row['sent'].items() if k not in self.ids}
                require(len(fresh)==2 and all(v[:2]==[self.key[target],'replicated'] for v in fresh.values()),'send')
                self.ids.extend(fresh)
                pending[target]=set(fresh),row['source']
                self.log('turn',dict(actor=sender,action='send5',id=row['id'],targets=[target],ids=list(fresh),direct=[]))
        for target,(expected,digest) in pending.items():
            with self.opened([target]):
                require(set(self.command(target,'pull',inventory=True)['received'])==expected,'receipts')
                rows=self.command(target,'rows5')['rows']
                require([r.get('hash') for r in rows if r['direction']=='incoming']==[digest],'digest')
        with self.opened():
            self.verify_inventory({t:self.command(t,'poll',inventory=True) for t in LABELS})
        print('online verified',len(self.ids),flush=True)
        self.large=True
        if n==256:c,d=d,c
        for sender,target,phone in [(c,a,c),(a,d,d)]:
            if self.vm:
                live.assert_slot(1350)
                live.guard_phone(self.profile,phone,1350)
                disk=space.phone_reading(live.adb(self.profile,phone,'shell','df -k /data'),phone)
                require(disk['margin_bytes']>(n*4+512)*MIB,'mobile reserve')
            require(space.local_reading(self.local)['margin_bytes']>(n*6+512)*MIB,'host reserve')
            print('seal',sender,n,flush=True)
            with self.opened([sender]):
                seal=self.command(sender,'streamSeal',to=[target],mib=n)
            require(seal['bytes']==n*MIB and n*MIB<seal['wireBytes']<n*MIB*3,'size')
            print('carry',sender,target,seal['wireBytes'],flush=True)
            start=time.monotonic()
            carry(self,phone,n,seal,sender==a)
            seconds=time.monotonic()-start
            print('open',target,n,flush=True)
            with self.opened([target]):
                opened=self.command(target,'streamOpen',mib=n)
            for key in ('id','bytes','contentSha','wireBytes','wireSha'):
                require(seal[key]==opened[key],'mismatch '+key)
            write_new(self.out/(sender+'-stream.json'),dict(sender=sender,target=target,seal=seal,
                                                           opened=opened,carrierSeconds=seconds,mib=n))
            print('verified',sender,target,n,seal['elapsedMs'],opened['elapsedMs'],flush=True)
        self.large=False
        with self.opened():
            self.verify_inventory({t:self.command(t,'state',inventory=True) for t in LABELS})


if __name__=='__main__':
    os.environ['ENVELOPE_D4_BACKLOG']='120'
    g.main(Batch,[*HERE.glob('*.py'),*HERE.glob('*.inc'),*F.glob('*.py'),*F.glob('*.cs'),*F.glob('*.dart'),
        g.NET/'four.py',g.NET/'Program.cs',g.NET/'android/prepare.py',g.HERE/'check/verify.py',
        Path(live.__file__),Path(g.lab.__file__)])

