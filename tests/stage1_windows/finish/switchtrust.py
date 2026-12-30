"""Change trust locally after a cold start. Inspect file, text and offline audiences."""
from guard_round import PAIR, OTHER, ROOTS, LABELS, uuid, require
from group_round import C, START, ALL
from session_1230 import run


def setup(b):
    b.next_store([C],initial=True)
    b.urls[C]=b.local_url
    with b.sessions('enroll',ALL):
        b.seq[C]=0
        for d in START:
            r=b.call(d,'root',detail=True,history=True)
            b.enroll(d,r)
            b.contacts[d]=r['roster']['root_contact']
        for d in START:
            for t in START:
                if t!=d:b.call(d,'add',contact=b.contacts[t],remark='member-'+t)
        for d in ROOTS:b.link(d,2)


def switchtrust(b):
    setup(b)
    for owner in ROOTS:
        other=OTHER[owner]
        def send(gid,target):
            destinations=LABELS if target==other else (owner,PAIR[owner],C)
            for kind in ('text','file'):
                b.turn(owner,kind,destinations,gid=gid,value=uuid.uuid4().hex)
            for kind in ('seal','sealtext'):
                wire=b.local_action(owner,kind,gid=gid,value=uuid.uuid4().hex)['wire']
                for d in (other,PAIR[other],C):
                    expected='ok' if d in destinations else 'rejected'
                    b.check_import(d,'open',wire,expected)
                    if expected=='ok':b.check_import(d,'open',wire,'rejected')
        with b.sessions('initial-'+owner,ALL):
            b.seq[C]=0
            gid=b.turn(owner,'create',ALL,policy='verified',value='rights',users=[b.key_for(other),b.key_for(C)])
            b.turn(PAIR[other],'accept',ALL,gid=gid)
            b.turn(C,'accept',ALL,gid=gid)
            b.local_action(owner,'trust',gid=gid,value=b.key_for(other))
            send(gid,other)
            b.local_action(owner,'untrust',gid=gid,value=b.key_for(other))
            for kind in ('text','file','seal','sealtext'):
                b.refuse(owner,kind,gid=gid,value=uuid.uuid4().hex)
        with b.sessions('changed-'+owner,ALL):
            b.seq[C]=0
            g=b.call(owner,'rows',snapshot=True)['groups'][gid]
            require(not {b.key_for(other),b.key_for(C)}.intersection(g['trusted']),'zero trust')
            b.refuse(owner,'text',gid=gid,value=uuid.uuid4().hex)
            b.local_action(owner,'trust',gid=gid,value=b.key_for(C))
            send(gid,C)
    b.finish(ALL)


if __name__=='__main__':run(switchtrust)

