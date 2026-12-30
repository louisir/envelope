"""D5 lab. Four separate profiles, online attachments, portable files and backups."""
import base64
import sys
import uuid
from pathlib import Path

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent/'groups'))
import groups as g
from groups import LABELS, require

g.APP=g.mixed.APP=g.live.APP='com.iamlouis.envelope.fil05'
g.mixed.COMPONENT=g.APP+'/com.iamlouis.envelope.Net01'


class FileBatch(g.GroupBatch):
    def launch(self,d,label,/,**cfg):
        if cfg['mode']=='init':cfg['files']=True
        return super().launch(d,label,**cfg)

    def scenario(self):
        a,b,c,d=LABELS
        links=[(a,c,b),(b,d,a),(c,b,d),(d,a,c)]
        plan=[dict(sender=x,target=y,wrong=z,online=uuid.uuid4().hex,offline=uuid.uuid4().hex)
              for x,y,z in links]
        g.write_new(self.out/'plan.json',plan)
        pending={}

        def send(job):
            x,y=job['sender'],job['target']
            print('send',x,y,flush=True)
            r=self.command(x,'send5',to=[y],seed=job['online'],inventory=True)
            fresh={k:v for k,v in r['sent'].items() if k not in self.ids}
            self.ids.extend(fresh)
            require(len(fresh)==2 and all(v[0]==self.key[y] and v[1]=='replicated'
                                          for v in fresh.values()),'manifest and chunk')
            self.log('turn',dict(actor=x,action='send5',id=r['id'],targets=[y],ids=list(fresh),direct=[]))
            pending[y]=set(fresh),r['source']

        def receive(y):
            print('receive',y,flush=True)
            ids,source=pending[y]
            require(set(self.command(y,'pull',inventory=True)['received'])==ids,'file receipts')
            rows=self.command(y,'rows5')['rows']
            require([r.get('hash') for r in rows if r['direction']=='incoming']==[source],'file digest')

        # Recipient workers are closed at submit time.
        with self.opened((a,b)):
            for job in plan[:2]:send(job)
        with self.opened((c,d)):
            for y in (c,d):receive(y)
            for job in plan[2:]:send(job)
        with self.opened((a,b)):
            for y in (a,b):receive(y)
        with self.opened():
            self.verify_inventory({t:self.command(t,'poll',inventory=True) for t in LABELS})
            rest=[b,c,d]
            gid,_=self.turn(a,'create',name='backup-test',policy='normal',to=rest,targets=rest)
            for t in rest:
                _,s=self.turn(t,'accept',id=gid,targets=[k for k in LABELS if k!=t])
            self.verify_roster(s,dict.fromkeys(LABELS,'active'))
            self.turn(a,'text',id=gid,text='D2-'+uuid.uuid4().hex,targets=rest)
            for t in LABELS:self.command(t,'rows5')
            for job in plan:
                x,y,z=job['sender'],job['target'],job['wrong']
                print('seal',x,y,flush=True)
                seal=self.command(x,'seal5',to=[y],seed=job['offline'])
                wire=seal['wire']
                data=bytearray(base64.b64decode(wire,validate=True))
                i=len(data.rstrip())-60
                require(i>0,'wire length')
                data[i]=65 if data[i]!=65 else 66
                damaged=base64.b64encode(data).decode()
                for target,body,outcome in [(z,wire,'rejected'),(y,damaged,'rejected'),
                                           (y,wire,'accepted'),(y,wire,'duplicate')]:
                    result=self.command(target,'open5',wire=body)
                    # Windows rejects an already consumed counter before inserting a row.
                    if outcome=='duplicate' and (not self.vm or target.endswith('-W')):
                        require(result.get('exception')=='CryptographicException','replay counter')
                        outcome='rejected'
                    require(result['outcome']==outcome,'open '+outcome+' '+str(result.get('exception')))
            original={t:self.command(t,'rows5')['rows'] for t in LABELS}
        with self.opened():
            for t in LABELS:
                print('backup',t,flush=True)
                require(self.command(t,'rows5')['rows']==original[t],'reopen history')
                r=self.command(t,'backup5')
                require(r['before']==r['after'] and r['recovered']==self.key[t],'backup directory')
            self.verify_inventory({t:self.command(t,'rows5',inventory=True) for t in LABELS})
        print('finished',len(self.ids),flush=True)


if __name__=='__main__':
    g.main(FileBatch,[*HERE.glob('*.py'),*HERE.glob('*.cs'),*HERE.glob('*.dart'),
        g.NET/'four.py',g.NET/'Program.cs',g.NET/'android/prepare.py',g.HERE/'check/verify.py',
        Path(g.live.__file__),Path(g.lab.__file__)])

