"""Check the single-device estimator, then send real small linked group files independently."""
from store_run import run
from switchtrust import setup, C, START, ALL, LABELS, ROOTS, OTHER, require, uuid


def samples():
    for n in (2,4,8,16):
        chunks=32//n
        ceiling=(256*1024**2//n-(chunks+1)*128*1024)//2
        for shift in (-1,0,1):
            size=ceiling+shift
            yield [n,size,(size+4*1024**2-1)//(4*1024**2)]


def groupbudget(b):
    setup(b)
    with b.sessions('bounds'):
        for d in LABELS:
            before=b.call(d,'state')
            r=b.call(d,'checkBudget',samples=list(samples()))
            require(r['accepted']==[True,True,False]*4 and
                    all(r[k]==before[k] for k in ('contacts','messages','sent','received')),'limits')
    for owner in ROOTS:
        with b.sessions('files-'+owner,ALL):
            b.seq[C]=0
            for kind in ('normal','verified','consensus'):
                peer=OTHER[owner]
                gid=b.turn(owner,'create',ALL,policy=kind,value='budget',users=[b.key_for(peer),b.key_for(C)])
                b.turn(peer,'accept',ALL,gid=gid)
                b.turn(C,'accept',ALL,gid=gid)
                if kind=='verified':
                    for t in (peer,C):b.local_action(owner,'trust',gid=gid,value=b.key_for(t))
                b.turn(owner,'file',ALL,gid=gid,value=uuid.uuid4().hex)
    b.finish(ALL)


if __name__=='__main__':run(groupbudget)

