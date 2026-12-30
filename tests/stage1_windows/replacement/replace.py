"""After online delivery, replace four disposable identities with pending outboxes."""
import os
import sys
import uuid
from pathlib import Path
HERE=Path(__file__).resolve().parent
F=HERE.parent/'files'
sys.path.insert(0,str(F))
from files import FileBatch,g,LABELS,require
from groups import live


class Replacement(FileBatch):
    replacing=False

    def launch(self,d,label,/,**cfg):
        if self.replacing:
            require(cfg['mode']=='groups' and cfg['name']==self.names[d],'current disposable vault')
            cfg['case']='replace'
            label='replace-'+label
        return super().launch(d,label,**cfg)

    def scenario(self):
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
        self.replacing=True
        old=dict(self.key)
        staged={}
        before={}
        confirmed={}
        for sender,target in [(a,c),(b,d),(c,b),(d,a)]:
            print('stage and cancel',sender,flush=True)
            with self.opened([sender]):
                r=self.command(sender,'replaceStage',to=[target])
                state=r['after']
                require(state['key']==old[sender] and state['contacts']==3 and
                        r['staged'] in state['messages'] and r['staged'] in state['pending'] and
                        r['staged'] not in self.ids,'new pending item')
                cancel=self.command(sender,'replaceCancel')
                require(cancel['before']==state==cancel['after'] and cancel['candidate']!=old[sender],'cancel')
                staged[sender]=r['staged']
                before[sender]=state
        for sender in LABELS:
            state=before[sender]
            print('reopen and replace',sender,flush=True)
            with self.opened([sender]):
                change=self.command(sender,'replaceConfirm')
                require(change['before']==state and change['candidate']!=old[sender],'cancel durable')
                clean={'key':change['candidate'],'contacts':0,'messages':[],'pending':[],'rows':0,'results':0}
                require(change['after']==clean,'old data')
                confirmed[sender]=clean['key']
            self.key[sender]=clean['key']
            with self.opened([sender]):
                final=self.command(sender,'replaceRead')
                require(final['before']==clean==final['after'],'restart cleanup')
            print('isolated',sender,flush=True)
        require(len(set([*old.values(),*confirmed.values()]))==8 and len(set(staged.values()))==4,'distinct IDs')
        g.write_new(self.out/'replacement.json',dict(old=old,staged=staged,new=confirmed))


if __name__=='__main__':
    os.environ['ENVELOPE_D4_BACKLOG']='120'
    os.environ['ENVELOPE_D4_AUDIT']='1'
    g.main(Replacement,[*HERE.glob('*.py'),*HERE.glob('*.inc'),*F.glob('*.py'),*F.glob('*.cs'),*F.glob('*.dart'),
        g.NET/'four.py',g.NET/'Program.cs',g.NET/'android/prepare.py',g.HERE/'check/verify.py',
        Path(live.__file__),Path(g.lab.__file__)])

