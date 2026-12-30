"""D5 repair retest only. Original file and seal scenarios are not dispatched."""
from files import FileBatch, HERE, LABELS, g, require
import uuid


class BackupBatch(FileBatch):
    def scenario(self):
        a,*rest=LABELS
        marker='D2-'+uuid.uuid4().hex
        with self.opened():
            gid,_=self.turn(a,'create',name='proof-test',policy='normal',to=rest,targets=rest)
            for t in rest:
                _,s=self.turn(t,'accept',id=gid,targets=[k for k in LABELS if k!=t])
            self.verify_roster(s,dict.fromkeys(LABELS,'active'))
            _,s=self.turn(a,'text',id=gid,text=marker,targets=rest)
            for d in ('U-A','V-A'):
                require([m[0] for m in s[d]['group']['texts']]==[marker],'fixture')
                events=sorted(eid for eid,kind,_ in s[d]['group']['events'] if kind!='group_message')
                require(len(events)==4,'controls')
                before=self.command(d,'rows5')['rows']
                print('backup',d,flush=True)
                r=self.command(d,'backup5',groupId=gid,marker=marker)
                require(r['markerExcluded'] and sorted(r['payloadEvents'])==sorted(r['storedEvents'])==
                        r['before']['events']==events and r['before']==r['after'] and r['rows']==before and
                        not r['restoredRows'] and r['recovered']==self.key[d],'backup')
            final={t:self.command(t,'state',id=gid,inventory=True) for t in LABELS}
            self.verify_inventory(final)
        print('backup retest complete',flush=True)


if __name__=='__main__':
    g.main(BackupBatch,[*HERE.glob('*.py'),*HERE.glob('*.cs'),*HERE.glob('*.dart'),
        g.NET/'four.py',g.NET/'Program.cs',g.NET/'android/prepare.py',g.HERE/'check/verify.py',
        g.run.ROOT/'apps/envelope_app/lib/android_chat_store.dart',
        g.run.ROOT/'apps/envelope_app/lib/android_db_store.dart',
        g.run.ROOT/'apps/envelope_app/lib/main.dart',g.run.ROOT/'scripts/acceptance_live.py',
        g.run.ROOT/'scripts/acceptance_lab.py'])
