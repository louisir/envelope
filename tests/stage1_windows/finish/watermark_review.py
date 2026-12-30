from guarded_review import evidence, transport, report, must, Counter, ev, ALL
from watermark import CASES


def verify(folder,lib):
    read,real,retired,trace,calls=evidence(folder,lib,'watermark')
    after={d:r for phase,d,q,r in calls if phase=='reopen' and q['op']=='rows'}
    v1,=[r['roster'] for p,d,q,r in calls if p=='enroll' and d=='V-W' and q['op']=='root']
    v2=after['V-W']['roster']
    must(v1['root_contact']==v2['root_contact'] and v1['roster_version']==1 and
         v2['roster_version']==2 and set(after)==ALL,'versions')
    for d in ('U-A','U-W'):
        phase='stale-'+d
        attempts=[(q,r) for p,t,q,r in calls if p==phase and t==d]
        before=attempts[0][1]
        must([q.get('variant') for q,r in attempts[1:]]==list(CASES),'attempts')
        for q,r in attempts[1:]:
            must('denied' in r and all(before[k]==r[k] for k in
                 ('roster','sent','received','messages','contacts')),'side effect')
        served=[e['data'] for e in trace if e['case']==phase and e['role']=='refused']
        must([(r['variant'],r['actual'],r['served']) for r in served]==
             [(k,2,1 if k=='rollback' else 2) for k in CASES],'served')
        must(not any(e['case']==phase and e['data'].get('http','').endswith('/envelopes')
                     for e in trace),'stale delivery')
        starts=[e['data'] for e in trace if e['role']=='start' and e['data']['actor']==d]
        must(len(starts)==4 and len({x['store'] for x in starts})==1 and
             [x['fresh'] for x in starts]==[True,False,False,False],'restart')
    must(all(len(r['rows'])==len({m['id'] for m in r['rows']})==6 for r in after.values()),'message count')
    replicas,audit,sent=transport(folder,lib,read,trace,after)
    codes=Counter(e['data']['status'] for e in trace if 'http' in e['data'])
    must(len(sent)==18 and max(codes)<500,'traffic')
    return dict(real=real,scenario='watermark',signed=len(sent),replicas=replicas,head=audit['head'],
        rejected=10,statuses=dict(codes),trace=ev.sha(folder/'trace.jsonl'),
        end=retired['at'],formal_case_passed=False)


if __name__=='__main__':report(verify)
