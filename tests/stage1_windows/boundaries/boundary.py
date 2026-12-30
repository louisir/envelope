"""Real LAN + lab accounts only. No launcher or desktop activity."""
from pathlib import Path
import sys,uuid,contextlib,base64,hashlib,json
here=Path(__file__).resolve().parent
sys.path.insert(0,str(here.parent/'files'))
from files import FileBatch,g,require,LABELS
g.APP=g.mixed.APP=g.live.APP='com.iamlouis.envelope.edge21'
g.mixed.COMPONENT=g.APP+'/com.iamlouis.envelope.Net01'
sha=lambda b:hashlib.sha256(b).hexdigest()
encode=lambda b:base64.b64encode(b).decode()
decode=lambda s:base64.urlsafe_b64decode(s+'===')

class Boundary(FileBatch):
    def direct_test(self,src,dst):
        self.case='ackloss'
        self.traces[self.case]=[]
        original=self.names.copy(),self.card.copy(),self.key.copy()
        for d in [src,dst]:
            self.names[d]=uuid.uuid4().hex
            with self.launch(d,d,mode='init',name=self.names[d]) as init:
                self.card[d]=init.until('empty')
                self.key[d]=self.card[d]['KeyId']
        marker='D1-'+self.names[src]
        def setup(d,other):
            return dict(case=self.case,cluster=self.cluster,admin=self.admin,pin=self.pin,
                name=self.names[d],contact=self.card[other]['contact'],device=self.card[other]['DeviceId'],
                url=self.urls[d],host=self.ips[dst],local_ip=self.ips[d],peer=self.ips[other])
        receiver=setup(dst,src)
        with contextlib.ExitStack() as ports:
            if dst=='U-W':
                for kind in ('direct','route'):
                    receiver[kind]=ports.enter_context(g.endpoint(g.live.HOST,self.ips[src],lambda s,k=kind:self.gate(k,s)))
            with g.Four.launch(self,dst,dst,mode='listen',**receiver) as rx:
                ready=rx.until('listening')
                self.receiver=ready['listening']
                sender=dict(setup(src,dst),text=marker,direct=receiver.get('direct',self.receiver),
                    route=receiver.get('route',ready.get('route')))
                with g.Four.launch(self,src,src,mode='send',**sender) as tx:
                    staged=tx.until('staged')
                    binding=staged['staged']
                    eid=binding['EnvelopeId']
                    data=decode(staged['cipher'])
                    require(hashlib.sha256(data).digest()==decode(binding['EnvelopeSha256']) and
                            marker.encode() not in data and staged['body']==sha(marker.encode()),'envelope')
                    self.finish(tx,rx,binding,tx.until('end')['end'])
                rx.send('stop')
                end=rx.until('end')['end']
                require(end['id']==eid and end['count']==1 and end['outcome']=='Delivered','signed result')
                require(any(v['via']=='direct' and v['result']=='ack_lost' and decode(v['hash'])==hashlib.sha256(data).digest()
                    for v in self.traces[self.case]),'direct proof')
        for i in range(2):
            with self.opened([dst]):
                r=self.command(dst,'again',wire=encode(data))
                require(r['id']==eid and r['count']==1 and r['sha']==sha(data) and r['body']==staged['body']
                        and r['status']!='accepted','offline duplicate')
                if i:require(r['read']==previous,'unread')
                previous=r['read']
                self.command(dst,'diag',markers=[marker])
            self.log('repeat',dict(device=dst,cycle=i,wire=sha(data),outcome=r['status'],id=eid,read=r['read']))
        self.names,self.card,self.key=original
        print('verified direct/mailbox/offline',dst,flush=True)

    def check_sync_result(self,d,op,r):
        if getattr(self,'file_phase',False) and op in ('pull','poll'):
            sync=r.get('sync',{})
            require(not sync.get('Quarantined') and not sync.get('YieldedForSend'),'file sync')
            return
        super().check_sync_result(d,op,r)

    def scenario(self):
        a,b,c,d=LABELS
        if self.vm:
            for src,dst in [(a,d),(c,a)]:self.direct_test(src,dst)
        self.case='groups'
        self.traces[self.case]=[]
        plan=[(a,c,b),(b,d,a),(c,b,d),(d,a,c)]
        markers=[]
        files={}
        self.file_phase=True
        with self.opened():
            for x,y,z in plan:
                seed=uuid.uuid4().hex
                raw=bytes((i*73+ord(seed[i%32]))&255 for i in range(8192))
                markers.append(encode(raw[:48]))
                res=self.command(x,'send5',to=[y],seed=seed,inventory=True)
                require(res['source']==sha(raw),'file source')
                fresh=[i for i in res['sent'] if i not in self.ids]
                require(len(fresh)==2,'file inventory')
                direct={i for i in fresh if res['sent'][i][1].replace('_','')=='localpending' and res['sent'][i][2]=='delivered'}
                for row in res.get('direct',[]):
                    binding=g.normalized(row['binding'])
                    if binding['envelope_id'] in direct:self.direct_bindings[binding['envelope_id']]=binding
                self.direct.update(direct)
                require(set(self.direct_bindings)==self.direct,'direct file binding')
                self.ids.extend(i for i in fresh if i not in direct)
                files[y]=(fresh,sha(raw))
            for t in LABELS:
                result=self.command(t,'pull',inventory=True)
                require(set(result['received'])==set(files[t][0]),'file receipt')
                require([r['hash'] for r in self.command(t,'rows5')['rows'] if r['direction']=='incoming']==[files[t][1]],'content')
            for t in LABELS:
                polled=self.command(t,'poll',inventory=True)
                require(len(polled['sent'])==2 and all(v[2]=='delivered' for v in polled['sent'].values()),'file delivery')
            self.file_phase=False
            for x,y,z in plan:
                seal=self.command(x,'seal5',to=[y],seed=uuid.uuid4().hex)
                data=decode(seal['wire'])
                broken=bytearray(data)
                i=len(data.rstrip())-60
                broken[i]=65 if broken[i]!=65 else 66
                for kind,target,sample in [('recipient',z,data),('header',y,b'!'+data[1:]),('cut',y,data[:len(data)//2]),('body',y,broken)]:
                    r=self.command(target,'open5',wire=encode(sample),full=True)
                    require(r['outcome']=='rejected','unsafe import '+kind)
                    self.log('invalid',dict(device=target,kind=kind,sha=sha(sample),error=r['exception']))
                r=self.command(y,'open5',wire=encode(data),full=True)
                require(r['outcome']=='accepted' and r['id']==seal['id'],'valid file')
                print('file',y,flush=True)
            before={t:self.command(t,'rows5')['rows'] for t in LABELS}
            for t in LABELS:
                r=self.command(t,'edge')
                require(len(r['samples'])==15 and all(s['delta']==0 for s in r['samples']),'disk')
                self.log('resources',dict(device=t,samples=r['samples']))
                print('limits',t,flush=True)
        with self.opened():
            for t in LABELS:
                require(self.command(t,'rows5')['rows']==before[t],'reopen history')
                self.command(t,'diag',markers=markers)
            gid,_=self.turn(a,'create',name='isolation',policy='normal',to=[b,c,d],targets=[b,c,d])
            for t in (b,c,d):self.turn(t,'accept',id=gid,targets=[k for k in LABELS if k!=t])
            marker='D2-'+uuid.uuid4().hex
            self.turn(a,'text',id=gid,text=marker,targets=[b,c,d])
            for t in LABELS:
                r=self.command(t,'diag',markers=[marker,*markers])
                require(not r['hits'],'diagnostic export')
                self.log('export',dict(device=t,records=r['records'],size=r['exportBytes'],hits=r['hits']))
        print('finished',len(self.ids),flush=True)

if __name__=='__main__':
    g.os.environ['ENVELOPE_D4_AUDIT']='1'
    g.main(Boundary,[*here.glob('*.py'),*here.glob('*.inc'),g.NET/'four.py',g.NET/'Program.cs',
        g.NET/'android/prepare.py',here.parent/'files/files.py',here.parent/'stream/prepare.py',
        Path(g.live.__file__),Path(g.lab.__file__)])

