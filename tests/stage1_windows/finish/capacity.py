"""One full group on four endpoints plus independent local member stores."""
import sys
from guard_round import LABELS, ROOTS, OTHER, PAIR, uuid, require, Path
from receipt_run import run
import account_groups


def plan(out):
    size,policy,origin=out.name.split('_')[:3]
    n={'g10':10,'g20':20}[size]
    require(policy in ('normal','verified','consensus'),'policy')
    owner={'A':'U-A','W':'V-W'}[origin]
    extras=tuple('Guest'+str(i) for i in range(1,n-1))
    return policy,owner,extras


def capacity(b):
    policy,owner,extras=plan(b.out)
    account_groups.EXTRA=extras
    members=(*ROOTS,*extras)
    devices=(*LABELS,*extras)
    peer=OTHER[owner]
    absent=PAIR[peer]
    online=[d for d in devices if d!=absent]
    b.next_store(extras,initial=True)
    for d in extras:b.urls[d]=b.local_url
    with b.sessions('enroll',devices):
        b.seq.update(dict.fromkeys(extras,0))
        for d in members:
            r=b.call(d,'root',detail=True,history=True)
            b.enroll(d,r)
            b.contacts[d]=r['roster']['root_contact']
        for d in members:
            for t in members:
                if d!=t:b.call(d,'add',contact=b.contacts[t],remark='member-'+t)
        for d in ROOTS:b.link(d,2)
    expected={b.key_for(d):'active' for d in members}
    with b.sessions('create',devices):
        b.seq.update(dict.fromkeys(extras,0))
        gid=b.turn(owner,'create',devices,policy=policy,value='capacity',
                   users=[b.key_for(d) for d in members if d!=owner])
        for d in (absent,*extras):
            b.turn(d,'accept',devices,gid=gid)
        b.compare(b.snapshot(devices),gid,expected)
        if policy=='verified':
            for d in (owner,absent,*extras):
                for t in members:
                    if b.key_for(d)!=b.key_for(t):
                        b.local_action(d,'trust',gid=gid,value=b.key_for(t))
    def stage(d):
        waiting={}
        for kind in ('text','file'):
            seed=uuid.uuid4().hex
            r=b.call(d,'group',kind=kind,gid=gid,value=seed)
            ids=b.capture(d,r,devices)
            require(all(v[1]=='replicated' for v in ids.values()),'not replicated')
            b.log('item',dict(actor=d,gid=gid,kind=kind,seed=seed,ids=list(ids)))
            waiting.update(ids)
        return waiting
    with b.sessions('offline',online):
        b.seq.update(dict.fromkeys(extras,0))
        pending={d:stage(d) for d in (owner,*extras)}
        for d in online:b.call(d,'pull')
        for d,ids in pending.items():
            state=b.call(d,'poll')
            outstanding=[i for i in ids if state['sent'][i][2]!='delivered']
            require(len(outstanding)==2 and all(ids[i][0]==b.active[absent]['key']
                    for i in outstanding),'partial audience')
            b.log('waiting',dict(actor=d,gid=gid,absent=absent,ids=outstanding))
    with b.sessions('catchup',devices):
        b.seq.update(dict.fromkeys(extras,0))
        before=b.call(absent,'rows',snapshot=True)
        require(not any(m['conversation']==gid for m in before['rows']),'offline received')
        r=b.call(absent,'pull')
        require(len(set(r['received'])-set(before['received']))==2*len(pending),'catch-up count')
        for d,ids in pending.items():b.delivered(d,ids)
        reply=stage(absent)
        for d in online:b.call(d,'pull')
        b.delivered(absent,reply)
        snapshots=b.snapshot(devices)
        b.compare(snapshots,gid,expected)
        require(all(len(r['rows'])==len(members)*2 for r in snapshots.values()),'history')
        b.log('rotation',dict(owner=owner,policy=policy,gid=gid,absent=absent))
    b.finish(devices)


if __name__=='__main__':
    if Path(sys.argv[2]).parent.name=='capacity':
        from capacity_relay import main
        main(capacity)
    else:run(capacity)

