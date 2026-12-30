"""A/W file edges and restart with only part of the fanout stored."""
from rounds import LABELS, OTHER, main, require, uuid


def files(b):
    b.start()
    sizes=[0,1,4194303,4194304]
    previous=0
    for size in sizes:
        with b.sessions('files-'+str(size)):
            for d in ('U-W','U-A'):
                seed=uuid.uuid4().hex
                r=b.call(d,'file',key=b.key_for(OTHER[d]),size=size,seed=seed)
                b.log('source',dict(actor=d,seed=seed,size=size))
                ids=b.capture(d,r,n=max(1,(size+524287)//524288))
                for t in LABELS:
                    if t!=d:
                        b.call(t,'pull')
                b.delivered(d,ids)
                previous+=1
                for t in LABELS:
                    require(len(b.call(t,'state')['messages'])==previous,'one file '+t)
    size=4194305
    for d in ('U-W','U-A'):
        seed=uuid.uuid4().hex
        b.log('source',dict(actor=d,seed=seed,size=size))
        posts=b.cut('file-break-'+d,d,'file',key=b.key_for(OTHER[d]),seed=seed,size=size,nth=2)
        with b.sessions('file-partial-'+d):
            ids=b.capture(d,b.call(d,'state'),n=9)
            require(all(p['id'] in ids for p in posts),'part identity')
            target=next(t for t in LABELS if b.active[t]['key']==ids[posts[0]['id']][0])
            require(target!=d,'recipient')
            r=b.call(target,'pull')
            require(posts[0]['id'] in r['received'] and len(r['messages'])==previous,'partial visibility')
            b.log('partial',dict(actor=target,count=previous))
        with b.sessions('file-resume-'+d):
            b.flush(d,ids)
            for t in LABELS:
                if t!=d:
                    b.call(t,'pull')
            b.delivered(d,ids)
            previous+=1
            for t in LABELS:
                require(len(b.call(t,'state')['messages'])==previous,'file complete '+t)
    b.finish()


if __name__=='__main__':
    main(files)

