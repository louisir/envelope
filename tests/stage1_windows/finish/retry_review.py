from guarded_review import evidence, transport, report, must, Counter, ev, ALL


def verify(folder,lib):
    read,real,retired,trace,calls=evidence(folder,lib,'retry')
    after={d:r for phase,d,q,r in calls if phase=='reopen' and q['op']=='rows'}
    first=next(r for p,t,q,r in calls if p=='recover' and t=='V-W' and q['op']=='poll')
    injected=0
    for d in ('U-A','U-W'):
        mid,=[i for i,v in first['sent'].items() if v[0]==after[d]['key']]
        must(first['sent'][mid][2] in ('deferred','pending'),'no terminal')
        faults=[e['data'] for e in trace if e['role']=='fixture_503' and e['case']=='outage-'+d]
        must(faults and all(x==dict(actor=d,device=after['V-W']['key'],original=200,served=503) for x in faults),'faults')
        injected+=len(faults)
        queued=[r for p,t,q,r in calls if t==d and q.get('gap')]
        must(len(queued)==2 and all(not r['messages'] and r['queued']==[mid] for r in queued),'persisted')
        recovered=next(r for p,t,q,r in calls if t==d and p=='recover' and q['op']=='pull')
        must(recovered['received']==[mid] and len(recovered['messages'])==1,'same envelope')
    must(set(after)==ALL and all(len(r['rows'])==len({m['id'] for m in r['rows']})==3 for r in after.values()),'reopen')
    replicas,audit,sent=transport(folder,lib,read,trace,after)
    codes=Counter(e['data']['status'] for e in trace if 'http' in e['data'])
    failures=Counter((e['case'],e['role'],e['data']['http'],e['data']['status'])
                     for e in trace if e['data'].get('status',0)>=500)
    expected=Counter((e['case'],e['data']['actor'],'/v2/accounts/devices/lookup',503)
                     for e in trace if e['role']=='fixture_503')
    must(len(sent)==9 and failures==expected and codes[503]==injected,'unexpected failure')
    return dict(real=real,scenario='retry',signed=len(sent),replicas=replicas,head=audit['head'],
        fixture_503=injected,statuses=dict(codes),trace=ev.sha(folder/'trace.jsonl'),
        end=retired['at'],formal_case_passed=False)


if __name__=='__main__':report(verify)
