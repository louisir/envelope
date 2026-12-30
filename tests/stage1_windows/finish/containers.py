"""Normal import, unsupported container version, incomplete copy and restart."""
from base64 import b64decode,b64encode
import json
from guard_round import ROOTS, LABELS, PAIR, OTHER, uuid, require
from session_1230 import run


def variants(wire,kind):
    raw=b64decode(wire,validate=True)
    obj=json.loads(raw)
    require(obj['kind']==kind+'-v1','actual format')
    obj['kind']=kind+'-v999'
    return (b64encode(raw[:len(raw)//2]).decode(),b64encode(json.dumps(obj).encode()).decode())


def containers(b):
    b.start()
    with b.sessions('before'):
        for d in LABELS:b.talk(d)
    batch=[]
    with b.sessions('seal'):
        for d in LABELS:
            for op in ('sealtext','seal'):
                wire=b.call(d,op,seed=uuid.uuid4().hex,size=8193,key=b.key_for(OTHER[d]))['wire']
                batch.append((d,wire))
    with b.sessions('open'):
        for d,wire in batch:
            for t in (OTHER[d],PAIR[OTHER[d]]):
                for item in variants(wire,'device-seal'):
                    b.check_import(t,'open',item,'rejected')
                b.check_import(t,'open',wire,'ok')
            b.check_import(PAIR[d],'open',wire,'rejected')
    with b.sessions('export'):
        for d,wire in batch:
            for t in (OTHER[d],PAIR[OTHER[d]]):b.check_import(t,'open',wire,'rejected')
        previous=b.snapshot(LABELS)
        archives={d:b.call(d,'archive')['wire'] for d in LABELS}
    with b.sessions('import'):
        for d in ROOTS:
            wire=archives[PAIR[d]]
            prior=b.names[d]
            for item,wrong in [(archives[OTHER[d]],False),(wire,True),
                               *((v,False) for v in variants(wire,'device-history'))]:
                r=b.check_import(d,'restore',item,'rejected',wrong=wrong,prior=prior,snapshot=True)
                require(r['rows']==previous[d]['rows'],'rollback '+d)
            b.check_import(d,'restore',wire,'ok',prior=prior,snapshot=True)
    with b.sessions('after'):
        for d in LABELS:
            for src,wire in batch:
                if OTHER[src] in (d,PAIR[d]):b.check_import(d,'open',wire,'rejected')
        for d in LABELS:
            b.exchange(d,'text',[t for t in LABELS if t!=d],key=b.key_for(OTHER[d]),texts=[uuid.uuid4().hex])
    b.finish()


if __name__=='__main__':run(containers)

