"""The fresh C knows both accounts. Neither account trusts or has imported C."""
import time
from receipt_run import run
from guard_round import require, ROOTS, LABELS, OTHER, uuid
from group_round import ALL, START, C


def unknown(b):
    b.next_store([C],initial=True)
    b.urls[C]=b.local_url
    with b.sessions('enroll',ALL):
        b.seq[C]=0
        for d in START:
            r=b.call(d,'root',detail=True,history=True)
            b.enroll(d,r)
            b.contacts[d]=r['roster']['root_contact']
        for d in ROOTS:
            b.call(C,'add',contact=b.contacts[d],remark='target-'+d)
            b.call(d,'add',contact=b.contacts[OTHER[d]],remark='peer')
            b.link(d,2)
    bad={}
    good={}
    with b.sessions('queue',ALL):
        b.seq[C]=0
        for d in ROOTS:
            r=b.call(C,'text',key=b.key_for(d),texts=[uuid.uuid4().hex])
            bad.update(b.capture(C,r,[d,{'U-A':'U-W','V-W':'V-A'}[d]]))
        for d in ROOTS:
            r=b.call(d,'text',key=b.key_for(OTHER[d]),texts=[uuid.uuid4().hex])
            good[d]=b.capture(d,r)
        require(all(v[1]=='replicated' for v in list(bad.values())+
                    [v for m in good.values() for v in m.values()]),'queued')
    check=b.check_sync_result
    def mixed(d,op,r):
        if op!='pull' or b.case!='isolate':return check(d,op,r)
        s=r['sync']
        require(s.get('Quarantined',s.get('quarantined'))==1 and
                s.get('Imported',s.get('imported'))==(1 if d in ROOTS else 2) and
                not s.get('Duplicates',s.get('duplicates')) and not s.get('deferred_remaining'),'mixed '+d)
    b.check_sync_result=mixed
    with b.sessions('isolate',ALL):
        b.seq[C]=0
        for d in LABELS:
            r=b.call(d,'pull')
            require(len(r['messages'])==2 and b.key_for(C) not in r['contacts'],'unknown saved')
        for _ in range(6):
            r=b.call(C,'poll')
            if all(r['sent'][i][2]=='rejected' for i in bad):break
            time.sleep(1)
        else:raise RuntimeError('rejection missing')
        for d,ids in good.items():b.delivered(d,ids)
    b.check_sync_result=check
    with b.sessions('retry'):
        for d in LABELS:b.call(d,'pull')
        for d in LABELS:
            b.exchange(d,'text',[t for t in LABELS if t!=d],key=b.key_for(OTHER[d]),texts=[uuid.uuid4().hex])
    b.finish(ALL)


if __name__=='__main__':run(unknown)
