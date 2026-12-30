"""Modify only generated disposable copies between the two reads."""
from guard_round import OTHER, PAIR, LABELS, uuid, require


def mutate(b):
    b.start()
    samples={}
    with b.sessions('seal'):
        for d in ('U-A','V-A'):
            key=b.key_for(OTHER[d])
            for variant in ('grow','rewrite','shrink'):
                r=b.call(d,'mutateSeal',key=key,variant=variant)
                require(r['refused'] and r['unchanged'] and r['applied']==1 and not r['residual'],'partial seal')
            samples[d]=b.call(d,'seal',key=key,size=8193,seed=uuid.uuid4().hex)['wire']
    # Account contacts alone do not prove who owns the signing device.
    # Repeat with precisely the same offline bytes after a trusted exchange.
    with b.sessions('missing',['V-W']):
        r=b.check_import('V-W','open',samples['U-A'],'rejected')
        require(r['reason']=='InvalidOperationException' and not r['messages'],'missing directory')
    with b.sessions('refresh'):
        for d in samples:
            b.exchange(d,'text',[t for t in LABELS if t!=d],key=b.key_for(OTHER[d]),texts=[uuid.uuid4().hex])
    with b.sessions('open'):
        for d,wire in samples.items():
            for t in (OTHER[d],PAIR[OTHER[d]]):
                b.check_import(t,'open',wire,'ok')
    with b.sessions('again'):
        for d,wire in samples.items():
            for t in (OTHER[d],PAIR[OTHER[d]]):
                b.check_import(t,'open',wire,'rejected')
        for d in LABELS:
            b.exchange(d,'text',[t for t in LABELS if t!=d],key=b.key_for(OTHER[d]),texts=[uuid.uuid4().hex])
    b.finish()
