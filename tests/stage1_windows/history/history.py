"""D5 multi-device private LAN run. No key or recovery word crosses a process boundary."""
import base64
import sys
import uuid
from pathlib import Path

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent/'sync'))
import sync as s
from sync import LABELS, ROOTS, LINKS, PAIR, OTHER, require, write_new, digest

s.APP=s.live.APP=s.mixed.APP='com.iamlouis.envelope.his05'
s.mixed.COMPONENT=s.APP+'/com.iamlouis.envelope.Net01'


def damaged(wire):
    import json
    obj=json.loads(base64.b64decode(wire))
    raw=bytearray(base64.b64decode(obj['body']))
    raw[len(raw)//2]^=1
    obj['body']=base64.b64encode(raw).decode()
    return base64.b64encode(json.dumps(obj).encode()).decode()


def rows(r):
    return sorted([(m['id'],m['peer'],m['direction'],m['text'],m.get('hash'),m.get('size'),m['read']) for m in r['rows']])


class HistoryBatch(s.SyncBatch):
    def log(self,role,data):
        # No backup body or ciphertext in the trace.
        if 'wire' in data and isinstance(data['wire'],str):
            data=dict(data)
            data['wire_hash']=digest(base64.b64decode(data.pop('wire')))
        elif 'reply' in data and 'wire' in data['reply']:
            data=dict(data,reply=dict(data['reply']))
            data['reply']['wire_hash']=digest(base64.b64decode(data['reply'].pop('wire')))
        super().log(role,data)

    def check_import(self,d,op,wire,want,**kw):
        r=self.call(d,op,wire=wire,**kw)
        require(r.get('outcome')==want,f'{op} {d} {want} got {r.get("reason")}')
        return r

    def scenario(self):
        plan={d:dict(seed=uuid.uuid4().hex,size=size,seal=uuid.uuid4().hex,text=uuid.uuid4().hex)
              for d,size in zip(LABELS,[524289,0,524289,8192])}
        write_new(self.out/'plan.json',plan)
        with self.sessions('enroll'):
            for d in ROOTS:
                r=self.call(d,'root',detail=True,history=True)
                self.enroll(d,r)
                self.contacts[d]=r['roster']['root_contact']
                self.roster(d,r,1,1)
            for d in ROOTS:
                self.call(d,'add',contact=self.contacts[OTHER[d]],remark='history-'+d)
                self.link(d,2)
        prior=dict(self.names)
        for d in LABELS:
            with self.sessions('send-'+d,[d]):
                job=plan[d]
                r=self.call(d,'file',key=self.contacts[OTHER[d]]['key_id'],seed=job['seed'],size=job['size'])
                fresh={k:v for k,v in r['sent'].items() if k not in self.ids}
                self.ids.extend(fresh)
                targets=[t for t in LABELS if t!=d]
                n=max(1,(job['size']+524287)//524288)
                keys=[self.active[t]['key'] for t in targets]
                require(sorted(v[0] for v in fresh.values())==sorted(keys*n) and
                        all(v[1]=='replicated' for v in fresh.values()),'file fanout '+d+' '+str(len(fresh)))
                self.log('exchange',dict(actor=d,action='file',targets=targets,keys=keys,source=r['key'],
                    ids=list(fresh),parts=n,texts=[]))
        with self.sessions('receive'):
            for d in LABELS:self.call(d,'pull')
            for d in LABELS:
                poll=self.call(d,'poll')
                require(all(v[2]=='delivered' for v in poll['sent'].values()),'file receipts '+d)
                rr=self.call(d,'rows')
                require(len(rows(rr))==4,'online rows '+d+' '+str(len(rows(rr))))
            for d in ROOTS:
                self.exchange(d,'text',[k for k in LABELS if k!=d],texts=['history-'+plan[d]['text']],
                              key=self.contacts[OTHER[d]]['key_id'])
        expected={}
        with self.sessions('offline'):
            for d in LABELS:
                print('seal',d,flush=True)
                other=OTHER[d]
                for op in ('seal','sealtext'):
                    wire=self.call(d,op,key=self.contacts[other]['key_id'],seed=plan[d]['seal' if op=='seal' else 'text'],size=8192)['wire']
                    self.check_import(PAIR[d],'open',wire,'rejected')
                    self.check_import(other,'open',damaged(wire),'rejected')
                    for t in [other,PAIR[other]]:
                        self.check_import(t,'open',wire,'ok')
                        self.check_import(t,'open',wire,'rejected')
            for d in LABELS:
                expected[d]=rows(self.call(d,'rows'))
                require(len(expected[d])==10,'offline count')
        backups={}
        with self.sessions('archive'):
            for d in LABELS:
                r=self.call(d,'archive')
                require(rows(r)==expected[d],'restart')
                backups[d]=r['wire']
            for d in ROOTS:
                self.check_import(d,'restore',backups[PAIR[OTHER[d]]],'rejected')
                self.check_import(d,'restore',backups[PAIR[d]],'rejected',wrong=True)
                self.check_import(d,'restore',damaged(backups[PAIR[d]]),'rejected')
        original={d:self.active.pop(d) for d in ROOTS}
        self.next_store(ROOTS)
        with self.sessions('recover',ROOTS):
            for d in ROOTS:
                r=self.call(d,'root',detail=True,history=True,prior=prior[d])
                self.enroll(d,r)
                require(r['account']==original[d]['account'] and r['version']==3,'reauthorized')
                r=self.call(d,'revoke',device=original[d]['device'],detail=True)
                require(r['version']==4 and original[d]['device'] in r['roster']['revoked_device_ids'],'old revoked')
                for repeat in range(2):
                    r=self.check_import(d,'restore',backups[PAIR[d]],'ok',prior=prior[d])
                    require(rows(r)==expected[PAIR[d]] and r['contacts']==self.active[PAIR[d]]['contacts'],'restore rows '+d)
                expected[d]=rows(r)
        with self.sessions('restored'):
            for d in LABELS:
                require(rows(self.call(d,'rows'))==expected[d],'restored restart '+d)
            for d in ROOTS:
                self.exchange(d,'text',[k for k in LABELS if k!=d],texts=['recovered-'+uuid.uuid4().hex],
                              key=self.contacts[OTHER[d]]['key_id'])
            for d in LABELS:
                require(len(self.call(d,'rows',detail=True)['rows'])==12,'post recovery send')
        print('complete',len(self.ids),flush=True)


if __name__=='__main__':
    root=s.run.ROOT
    s.main(HistoryBatch,[*HERE.glob('*.py'),*HERE.glob('*.cs'),*HERE.glob('*.dart'),HERE.parent/'files/storage.dart',
        *[root/'apps/envelope_app/lib'/name for name in ['device_files.dart','main.dart','android_db_store.dart',
            'android_multi_device.dart','android_relay_ha_store.dart']],
        *[root/'apps/envelope_windows/Envelope.Windows.Core/Application'/('EnvelopeClientEngine.'+x+'cs')
          for x in ('','Files.','DeviceFiles.','MultiDevice.')]])

