from guarded_review import evidence, report, verify_transport, must, Counter, ev
from limit import ROOTS, LABELS, EXTRAS, NEW, DROP, REJECTED, owner_for


def verify(folder,lib):
    read,real,retired,trace,calls=evidence(folder,lib,'limit')
    owner=owner_for(folder)
    other=next(d for d in ROOTS if d!=owner)
    after={d:r for p,d,q,r in calls if p=='reopen' and q['op']=='rows'}
    before={d:r for p,d,q,r in calls if p=='eight'}
    must(set(after)==set(LABELS)|set(EXTRAS[:-1])|{NEW} and set(before)==set(LABELS)|set(EXTRAS),'members')
    old,=[r for p,d,q,r in calls if p=='old' and d==DROP]
    must(old['denied']=='AUTH_FAILED' and old['key']==before[DROP]['key'] and
         old['received']==before[DROP]['received'],'old')
    steps=[(q,r) for p,d,q,r in calls if d==owner and q['op'] in ('root','approve','revoke')]
    must([r['version'] for q,r in steps]==list(range(1,9))+[8,9,10],'versions')
    must('denied' in steps[8][1] and steps[8][1]['roster']==steps[7][1]['roster'] and
         all('denied' not in r for i,(q,r) in enumerate(steps) if i!=8),'ninth')
    waiting,=[r for p,d,q,r in calls if d==REJECTED and q['op']=='state']
    must(waiting['pending'] and not waiting.get('bound'),'unapproved')
    excluded=steps[8][0]['request']['device_id']
    for (q,r),n in zip(steps,[1,2,3,4,5,6,7,8,8,7,8]):
        devices=r['roster']['devices']
        must(n==len(devices)==len({m['device_id'] for m in devices})==
             len({m['device_contact']['key_id'] for m in devices}) and
             all(m['device_id']!=excluded for m in devices),'unique')
    must(after[owner]['roster']['revoked_device_ids']==[old['device']] and
         after[owner]['version']==10 and after[other]['version']==1,'replaced')
    targets={}
    exchanges=[]
    for e in trace:
        if e['role']!='exchange':continue
        x=e['data']
        states=before if e['case']=='eight' else after
        keys=Counter(r['key'] for d,r in states.items() if d!=x['actor'])
        must(len(x['ids'])==8 and not set(x['ids'])&targets.keys() and
             keys==Counter(x['keys']) and x['source']==states[x['actor']]['key'],'audience')
        targets.update(dict.fromkeys(x['ids'],x['source']))
        exchanges.append((x['ids'],keys))
    snapshots=list(after.values())+[old]
    replicas,audit,sent=verify_transport(folder,lib,read,snapshots,targets,exchanges,after,{old['key']})
    must(all(set(r['received'])=={i for i,k in sent.items() if k==r['key']} for r in snapshots),'inbox')
    for d,r in after.items():
        must(len(r['rows'])==len({m['id'] for m in r['rows']})==(4 if d==NEW else 6),'history')
    codes=Counter(e['data']['status'] for e in trace if 'http' in e['data'])
    must(len(sent)==48 and max(codes)<500,'traffic')
    return dict(real=real,scenario='limit',owner=owner,signed=len(sent),replicas=replicas,head=audit['head'],
        steps=[1,2,3,4,5,6,7,8,8,7,8],statuses=dict(codes),trace=ev.sha(folder/'trace.jsonl'),
        end=retired['at'],formal_case_passed=False)


if __name__=='__main__':report(verify)
