"""Four single-device lab identities, public intro payloads, no camera or clipboard."""
import os
import sys
import time
import uuid
from pathlib import Path

HERE=Path(__file__).resolve().parent
F=HERE.parent/'files'
sys.path.insert(0,str(F))
from files import FileBatch,g,LABELS,require


class Batch(FileBatch):
    def scenario(self):
        a,b,c,d=LABELS
        circle=[(a,b),(b,d),(d,c),(c,a)]
        expected={x:set() for x in LABELS}
        for owner,responder in circle:
            print('intro',owner,responder,flush=True)
            with self.opened([owner,responder]):
                def execute(actor,op,peer,**more):
                    answer=self.command(actor,op,to=[peer],**more)
                    require(answer['before']==sorted(expected[actor]),'stale contacts')
                    if answer.get('peer'):
                        require(answer['peer']==self.key[peer],'different identity')
                        expected[actor].add(self.key[peer])
                    require(answer['after']==sorted(expected[actor]),'wrong contacts')
                    return answer
                def publish(ttl):
                    reply=execute(owner,'introPublish',responder,ttl=ttl)
                    require(reply['payload'].startswith('envelope-intro-v1:'),'wire format')
                    return {k:reply[k] for k in ('session','payload')}
                expired=publish(5)
                valid=publish(600)
                def respond(op):
                    ans=execute(responder,op,owner,**valid)
                    require(ans['peer']==self.key[owner],'contact')
                    if self.vm and responder in self.phones:
                        require(('已发送互加请求' in ans['status'])==('refused' not in ans),'wrong status')
                    return ans
                def poll(found):
                    r=execute(owner,'introPoll',responder,**valid)
                    require(('peer' in r)==found,'unexpected polling result')
                poll(False)
                require(respond('introFail').get('refused'),'loss not seen')
                poll(False)
                require('refused' not in respond('introReply'),'retry failed')
                poll(True)
                require(respond('introRepeat').get('refused'),'session reused')
                poll(True)
                time.sleep(6)
                require(execute(responder,'introExpired',owner,**expired).get('refused'),'expired accepted')
            print('paired',owner,responder,flush=True)
        with self.opened():
            for t in LABELS:
                state=self.command(t,'introState')
                require(state['after']==sorted(expected[t]) and len(state['after'])==2,'persistent pairs')
        # Four ordinary online 8 KiB attachments, each with a manifest and one chunk.
        pending={}
        for sender,target in circle:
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
if __name__=='__main__':
    os.environ['ENVELOPE_D4_BACKLOG']='120'
    g.main(Batch,[*HERE.glob('*.py'),*HERE.glob('*.inc'),*F.glob('*.py'),*F.glob('*.cs'),*F.glob('*.dart'),
        g.NET/'four.py',g.NET/'Program.cs',g.NET/'android/prepare.py',g.HERE/'check/verify.py',
        Path(g.live.__file__),Path(g.lab.__file__)])

