from guarded_review import evidence, transport, report, must, Counter, ev, ALL


def verify(folder,lib):
    read,real,retired,trace,calls=evidence(folder,lib,'pressure')
    after={d:r for phase,d,q,r in calls if phase=='reopen' and q['op']=='rows'}
    must(set(after)==ALL and all(len(r['rows'])==len({m['id'] for m in r['rows']})==8 for r in after.values()),'rows')
    replicas,audit,sent=transport(folder,lib,read,trace,after)
    waits={}
    for d in ALL:
        x,=[e['data'] for e in trace if e['role']=='admission' and e['case']=='limited-'+d]
        a,b=x['attempts']
        must(x['actor']==d and (a['status'],b['status'])==(429,200) and a['delay']>=249 and
             all(a[k]==b[k] for k in ('id','operation','digest')) and
             a['nonce_hash']!=b['nonce_hash'] and b['ms']-a['delay']>=990,'store retry')
        waits[d]=b['ms']-a['delay']
        for phase in ('limited-','normal-'):
            req,=[e['data'] for e in trace if e['role']=='exchange' and e['case']==phase+d]
            must(req['actor']==d and set(req['targets'])==ALL-{d} and
                 (a['id'] in req['ids'])==(phase=='limited-'),'switch')
    codes=Counter(e['data']['status'] for e in trace if 'http' in e['data'])
    must(len(sent)==24 and max(codes)<500 and codes[429]==4,'status')
    return dict(real=real,scenario='pressure',signed=len(sent),replicas=replicas,head=audit['head'],
        waits=waits,statuses=dict(codes),trace=ev.sha(folder/'trace.jsonl'),
        end=retired['at'],formal_case_passed=False)


if __name__=='__main__':report(verify)
