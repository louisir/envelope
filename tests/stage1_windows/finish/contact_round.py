"""Stop between approval and import, then compare concurrent contact snapshots."""
import contextlib
from rounds import main, ROOTS, LABELS, PAIR, OTHER, require, s


@contextlib.contextmanager
def reopen_pending(b):
    # The two requesters have durable pending keys, not an active account.
    # Never reinitialize either store as a fresh device on reopen.
    b.case='complete'
    print(b.case,flush=True)
    b.workers={}
    b.seq=dict.fromkeys(LABELS,0)
    with contextlib.ExitStack() as stack:
        try:
            for d in LABELS:
                require(d not in b.fresh,'uninitialized pending store')
                b.log('start',dict(actor=d,store=b.names[d],fresh=False))
                job=stack.enter_context(b.launch(d,d,mode='sync',name=b.names[d],fresh=False,
                    url=b.urls[d],pin=b.pin,case='sync',cluster=b.cluster,admin=b.admin,
                    local_ip=b.ips.get(d,s.live.HOST),peer=s.live.HOST))
                b.workers[d]=job
                ready=job.until('ready')
                require(ready['ready'] and ready['bound']==(d in ROOTS),'pending state '+d)
            yield
        finally:
            for job in b.workers.values():
                with contextlib.suppress(Exception):
                    job.send('stop')


def contacts(b):
    requests={}
    approvals={}
    with b.sessions('approval'):
        for d in ROOTS:
            r=b.call(d,'root',history=True,detail=True)
            b.enroll(d,r)
            b.contacts[d]=r['roster']['root_contact']
            b.roster(d,r,1,1)
        for d in ROOTS:
            t=PAIR[d]
            b.call(d,'add',contact=b.contacts[OTHER[d]],remark='base-'+d)
            requests[t]=req=b.call(t,'request')['request']
            approvals[t]=b.call(d,'approve',request=req,challenge=req['challenge'],detail=True)['approval']
    with reopen_pending(b):
        for d in ROOTS:
            t=PAIR[d]
            r=b.call(t,'complete',approval=approvals[t],detail=True)
            b.enroll(t,r)
            require(r['device']==requests[t]['device_id'] and r['roster']==approvals[t]['roster'] and
                    r['contacts']==b.active[d]['contacts'],'resumed pairing')
            b.roster(d,r,2,2)
            b.roster(d,b.call(d,'state',detail=True),2,2)
    for index in range(2):
        with b.sessions('race-'+str(index)):
            for d in ROOTS:
                w,a=sorted([d,PAIR[d]],key=lambda x:x[-1],reverse=True)
                key=b.key_for(OTHER[d])
                edits={t:f'concurrent-{index}-{t}' for t in (w,a)}
                ids={}
                for t in (w,a):
                    current=b.call(t,'edit',key=key,remark=edits[t])
                    ids[t]=b.capture(t,current,(w,a))
                winner=max((w,a),key=lambda t:b.active[t]['device'])
                for t in ((a,w) if index==0 else (w,a)):
                    b.call(t,'pull')
                for t in (w,a):
                    b.delivered(t,ids[t])
                    require(b.call(t,'state')['contacts']=={key:edits[winner]},'tie break '+t)
                b.log('race',dict(pair=[w,a],winner=winner,value=edits[winner]))
    with b.sessions('delete'):
        for d in ROOTS:
            b.change(d,'delete')
    with b.sessions('readd'):
        for d in ROOTS:
            for t in (d,PAIR[d]):
                require(b.call(t,'state')['contacts']=={},'persistent deletion')
            b.change(PAIR[d],'add','restored-'+d)
        for d in LABELS:
            b.talk(d)
    b.finish()


if __name__=='__main__':
    main(contacts)

