from guarded_review import evidence, transport, report, must, Counter, ev, ALL
from guard_round import ROOTS, PAIR


def verify(folder,lib):
    read,real,retired,trace,calls=evidence(folder,lib,'legacy')
    after={d:r for phase,d,q,r in calls if phase=='reopen' and q['op']=='rows'}
    samples,=[e['data'] for e in trace if e['role']=='legacy_sample']
    h=samples['hashes']
    must(samples['loopback'] and len(set(h.values()))==3 and set(after)==ALL,'samples')
    current={d:r['wire_hash'] for p,d,q,r in calls if p=='current' and q['op']=='sealtext'}
    for d in ALL:
        owner=d if d in ROOTS else PAIR[d]
        peer=next(t for t in ROOTS if t!=owner)
        baseline,first,second=[(q,r) for p,t,q,r in calls if p=='legacy' and d==t]
        must(baseline[0]['op']=='rows' and [first[0]['wire_hash'],second[0]['wire_hash']]==[h['control'],h[owner]],'sample')
        for q,r in (first,second):
            must(q['op']=='open' and r['outcome']=='rejected' and r['reason'] and
                 all(r[k]==baseline[1][k] for k in ('rows','sent','received','groups','contacts','roster')),'refusal')
        actual=[(q['wire_hash'],r['outcome']) for p,t,q,r in calls if p=='current' and d==t and q['op']=='open']
        must(actual==[(current[peer],'ok'),(current[peer],'rejected')],'new format')
        must(len(after[d]['rows'])==len({r['id'] for r in after[d]['rows']})==7,'history')
    replicas,audit,sent=transport(folder,lib,read,trace,after)
    codes=Counter(e['data']['status'] for e in trace if 'http' in e['data'])
    must(len(sent)==18 and max(codes)<500,'traffic')
    return dict(real=real,scenario='legacy',signed=len(sent),replicas=replicas,head=audit['head'],
        rejected_legacy=8,imported=4,replays=4,statuses=dict(codes),trace=ev.sha(folder/'trace.jsonl'),
        end=retired['at'],formal_case_passed=False)


if __name__=='__main__':report(verify)
