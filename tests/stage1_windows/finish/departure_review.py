from guarded_review import evidence, transport, report, must, Counter, ev
from departure import FOUR, D, C, DEVICES, ROOTS, LABELS, OTHER
from ballot import MEMBERS


def verify(folder,lib):
    read,real,retired,trace,calls=evidence(folder,lib,'departure')
    after={d:r for p,d,q,r in calls if p=='reopen' and q['op']=='rows'}
    must(set(after)==set(DEVICES),'reopen')
    replicas,audit,sent=transport(folder,lib,read,trace,after,roots=MEMBERS)
    for owner in ROOTS:
        for policy in ('normal','verified','consensus'):
            phase=policy+'-'+owner
            first,second=[r['gid'] for p,d,q,r in calls if p==phase and q.get('kind')=='create']
            for d in LABELS:
                snapshots=[r['groups'][first] for p,t,q,r in calls if p==phase and t==d and
                           q['op']=='rows' and q.get('detail')]
                status='accepted' if policy=='consensus' else 'pending'
                must([g['active'] for g in snapshots]==[True,True,False] and
                     [g['members'][after[D]['account']] for g in snapshots]==[status,status,'left'] and
                     snapshots[1]['members'][after[C]['account']]=='left','effective membership')
                must(not after[d]['groups'][first]['active'] and
                     after[d]['groups'][first]['members']==snapshots[-1]['members'],'dissolution')
            for d in FOUR:
                closed=after[d]['groups'][second]
                must(not closed['active'] and closed['members'][after[owner]['account']]=='left' and
                     Counter(closed['members'].values())=={'active':3,'left':1},'owner exit')
                must(sum(m['conversation']==first for m in after[d]['rows'])==int(d in LABELS),
                     'active recipients')
            denied=[d for p,d,q,r in calls if p==phase and 'denied' in r]
            must(denied==[C]+([D] if policy=='consensus' else [])+[C,owner,OTHER[owner]],'refusals')
    codes=Counter(e['data']['status'] for e in trace if 'http' in e['data'])
    must(len(sent)==334 and max(codes)<500,'delivery')
    return dict(real=real,scenario='departure',signed=len(sent),replicas=replicas,head=audit['head'],
                groups=12,refused=26,statuses=dict(codes),trace=ev.sha(folder/'trace.jsonl'),
                end=retired['at'],formal_case_passed=False)


if __name__=='__main__':report(verify)

