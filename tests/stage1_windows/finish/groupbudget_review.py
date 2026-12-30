from guarded_review import evidence, transport, report, must, Counter, ev
from groupbudget import ALL, START, LABELS, ROOTS
from hashlib import sha256


def verify(folder,lib):
    read,real,retired,trace,calls=evidence(folder,lib,'groupbudget')
    after={d:r for p,d,q,r in calls if p=='reopen' and q['op']=='rows'}
    must(set(after)==set(ALL),'clients')
    replicas,audit,sent=transport(folder,lib,read,trace,after,roots=START)
    for d in LABELS:
        q,r=next((q,r) for p,t,q,r in calls if t==d and q['op']=='checkBudget')
        boundaries=set()
        must(len(q['samples'])==len(r['accepted'])==12,'samples')
        for (n,size,chunks),ok in zip(q['samples'],r['accepted']):
            must((chunks-1)*4194304<size<=chunks*4194304,'chunk count')
            delta=n*(size*2+131072*(1+chunks))-268435456
            boundaries.add((n,delta))
            must(ok==(delta<=0),'guard')
        must(boundaries=={(n,2*n*i) for n in (2,4,8,16) for i in (-1,0,1)},'coverage')
    expected={}
    for owner in ROOTS:
        created={r['gid']:q['policy'] for p,d,q,r in calls if d==owner and q.get('kind')=='create'}
        must(set(created.values())=={'normal','verified','consensus'} and len(created)==3,'policies')
        for gid in created:
            seed,=[q['value'] for p,d,q,r in calls if d==owner and q.get('gid')==gid and q.get('kind')=='file']
            expected[gid]=sha256(bytes((i*73+ord(seed[i%32]))&255 for i in range(8192))).hexdigest()
    for r in after.values():
        must(len(r['rows'])==6 and {m['conversation']:m['hash'] for m in r['rows']}==expected,'signed content')
    codes=Counter(e['data']['status'] for e in trace if 'http' in e['data'])
    must(len(sent)==96 and max(codes)<500,'transport')
    return dict(real=real,scenario='groupbudget',signed=len(sent),replicas=replicas,head=audit['head'],
        guard_samples=48,files=6,statuses=dict(codes),trace=ev.sha(folder/'trace.jsonl'),
        end=retired['at'],formal_case_passed=False)


if __name__=='__main__':report(verify)

