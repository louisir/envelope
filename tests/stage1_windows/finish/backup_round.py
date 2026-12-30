"""Revoke the exporting device, reopen, retry the same archive, then communicate."""
from rounds import LABELS, ROOTS, PAIR, main, require
from history import rows, damaged, LINKS


def backups(b):
    b.start()
    saved={}
    with b.sessions('baseline'):
        for d in LABELS:
            b.talk(d)
        for d in LINKS:
            saved[d]=b.call(d,'archive',automatic=True)['wire']
    with b.sessions('valid'):
        for d in ROOTS:
            original=rows(b.call(d,'rows'))
            data=saved[PAIR[d]]
            for w,want in ((damaged(data),'rejected'),(data,'ok')):
                r=b.check_import(d,'restore',w,want)
                require(rows(r)==original,'unexpected change')
        for d in LINKS:
            b.call(d,'rows',detail=True)
    b.old={d:b.active.pop(d) for d in LINKS}
    with b.sessions('revoke',ROOTS):
        for d in ROOTS:
            r=b.call(d,'revoke',device=b.old[PAIR[d]]['device'],detail=True)
            b.roster(d,r,3,1)
    with b.sessions('revoked',ROOTS):
        for d in ROOTS:
            current=b.call(d,'rows',detail=True)
            b.roster(d,current,3,1)
            r=b.check_import(d,'restore',saved[PAIR[d]],'rejected')
            require(rows(current)==rows(r) and r['contacts']==current['contacts'] and
                    current['proofs']==r['proofs'],'stale archive changed local state')
        for d in ROOTS:
            b.talk(d)
    with b.sessions('old',LINKS):
        for d in LINKS:
            b.denied(d)
    b.finish(ROOTS)


if __name__=='__main__':
    main(backups)

