"""Restore in clean same-platform stores, stop at a durable checkpoint, then retire the old devices."""
from rounds import main, require, LABELS, ROOTS, PAIR, OTHER, uuid
from history import rows, damaged
from group_round import ALL, START, C


def same_restore(b):
    b.next_store([C],initial=True)
    b.urls[C]=b.local_url
    with b.sessions('enroll',ALL):
        b.seq[C]=0
        for d in START:
            r=b.call(d,'root',detail=True,history=True)
            b.enroll(d,r)
            b.contacts[d]=r['roster']['root_contact']
        for d in START:
            for peer in START:
                if peer!=d:b.call(d,'add',contact=b.contacts[peer],remark='friend-'+peer)
        for d in ROOTS:b.link(d,2)
    prior=dict(b.names)
    groups=[]
    expected={b.key_for(t):'active' for t in START}
    for policy in ('normal','verified','consensus'):
        with b.sessions(policy,ALL):
            b.seq[C]=0
            for d in ROOTS:
                peer=OTHER[d]
                gid=b.turn(d,'create',ALL,policy=policy,value=policy+d,users=[b.key_for(peer),b.key_for(C)])
                groups.append((d,policy,gid))
                b.turn(PAIR[peer],'accept',ALL,gid=gid)
                b.turn(C,'accept',ALL,gid=gid)
                b.turn(d,'rename',ALL,gid=gid,value='rename-'+gid[:8])
                b.compare(b.snapshot(ALL),gid,expected)
                if policy=='verified':
                    for p in (peer,C):b.local_action(d,'trust',gid=gid,value=b.key_for(p))
                b.turn(d,'text',ALL,gid=gid,value=uuid.uuid4().hex)
                b.turn(d,'file',ALL,gid=gid,value=uuid.uuid4().hex)
    before={}
    with b.sessions('archive',ALL):
        b.seq[C]=0
        for d in ROOTS:
            b.exchange(d,'text',[x for x in LABELS if x!=d],key=b.key_for(OTHER[d]),texts=[uuid.uuid4().hex])
        for d in ALL:
            before[d]=b.call(d,'archive' if d in ROOTS else 'rows',snapshot=True,detail=True)
            require(len(before[d]['groups'])==6 and len(before[d]['rows'])==(12 if d==C else 14),'baseline')
    b.old={d:b.active.pop(d) for d in ROOTS}
    b.next_store(ROOTS)
    recovered=dict(b.names)
    with b.sessions('replace',ROOTS):
        for d in ROOTS:
            r=b.call(d,'root',detail=True,history=True,prior=prior[d])
            b.enroll(d,r)
            require(r['account']==before[d]['account'] and r['version']==3,'restore root')
    with b.sessions('resume',ROOTS):
        for d in ROOTS:
            r=b.call(d,'rows',snapshot=True,detail=True)
            require(not r['rows'] and not r['groups'] and r['version']==3,'empty recovery checkpoint')
            data=before[d]['wire']
            for wire,wrong in [(before[OTHER[d]]['wire'],False),(data,True),(damaged(data),False)]:
                r=b.check_import(d,'restore',wire,'rejected',wrong=wrong,snapshot=True,prior=prior[d])
                require(not r['rows'] and not r['groups'],'partial restore')
            for _ in range(2):
                r=b.check_import(d,'restore',data,'ok',prior=prior[d],snapshot=True)
                require(rows(r)==rows(before[d]) and r['contacts']==before[d]['contacts'] and
                        r['proofs']==before[d]['proofs'],'same-platform import '+d)
    # Archives require a still-authorized source. Revoke only after both
    # replacement stores have finished importing their authenticated snapshot.
    with b.sessions('retire',ROOTS):
        for d in ROOTS:
            r=b.call(d,'revoke',device=before[d]['device'],detail=True)
            require(r['version']==4 and r['roster']['revoked_device_ids']==[before[d]['device']],'revocation')
    # No source store mutation during recovery. Use the same old credentials
    # only in the isolated lab after the revocations are committed.
    b.names.update({d:prior[d] for d in ROOTS})
    with b.sessions('old',ROOTS):
        for d in ROOTS:b.denied(d)
    b.names.update(recovered)
    with b.sessions('restored',ALL):
        b.seq[C]=0
        snap=b.snapshot(ALL)
        for d in ALL:require(rows(snap[d])==rows(before[d]),'reopen '+d)
        for d,policy,gid in groups:
            if policy=='verified':
                b.refuse(d,'text',gid=gid,value='no trust')
                for peer in (OTHER[d],C):b.local_action(d,'trust',gid=gid,value=b.key_for(peer))
            b.turn(d,'text',ALL,gid=gid,value=uuid.uuid4().hex)
        for d in LABELS:
            b.exchange(d,'text',[x for x in LABELS if x!=d],key=b.key_for(OTHER[d]),texts=[uuid.uuid4().hex])
    with b.sessions('reopen',ALL):
        b.seq[C]=0
        after=b.snapshot(ALL)
        for d in ALL:require(len(after[d]['rows'])==(18 if d==C else 24),'final '+d)
    print('complete',len(b.ids),flush=True)


if __name__=='__main__':main(same_restore)
