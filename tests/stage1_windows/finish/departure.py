"""Group continuity and closure with pending, accepted and departing members."""
from guard_round import ROOTS, LABELS, OTHER, PAIR, uuid
from group_round import C, ALL
from ballot import enroll, DEVICES, GUESTS
from session_1230 import run

D=GUESTS[1]
FOUR=(*ALL,D)


def departure(b):
    enroll(b)
    for owner in ROOTS:
        peer=OTHER[owner]
        for policy in ('normal','verified','consensus'):
            with b.sessions(policy+'-'+owner,FOUR):
                b.seq[C]=b.seq[D]=0
                users=[b.key_for(peer),b.key_for(C)]
                gid=b.turn(owner,'create',ALL,policy=policy,value='leaving',users=users)
                b.turn(peer,'accept',ALL,gid=gid)
                b.refuse(C,'text',gid=gid,value=uuid.uuid4().hex)
                b.turn(C,'accept',ALL,gid=gid)
                b.turn(owner,'invite',FOUR,gid=gid,users=[b.key_for(D)])
                if policy=='consensus':
                    b.turn(D,'accept',FOUR,gid=gid)
                    b.refuse(D,'text',gid=gid,value=uuid.uuid4().hex)
                b.snapshot(FOUR)
                b.turn(C,'leave',FOUR,gid=gid)
                remaining=(*LABELS,D)
                b.snapshot(remaining)
                b.refuse(C,'text',gid=gid,value=uuid.uuid4().hex)
                if policy=='verified':
                    b.local_action(owner,'trust',gid=gid,value=b.key_for(peer))
                b.turn(owner,'text',LABELS,gid=gid,value=uuid.uuid4().hex)
                b.turn(D,'leave',remaining,gid=gid)
                b.refuse(owner,'text',gid=gid,value=uuid.uuid4().hex)
                gid=b.turn(owner,'create',FOUR,policy=policy,value='owner leaves',users=[*users,b.key_for(D)])
                for d in (peer,C,D):b.turn(d,'accept',FOUR,gid=gid)
                b.turn(owner,'leave',FOUR,gid=gid)
                b.refuse(peer,'text',gid=gid,value=uuid.uuid4().hex)
                b.snapshot(FOUR)
    b.finish(DEVICES)


if __name__=='__main__':run(departure)

