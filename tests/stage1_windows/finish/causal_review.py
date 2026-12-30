from guarded_review import evidence, transport, report, must, Counter, ev
from group_round import ALL, START
from guard_round import ROOTS, PAIR, OTHER


def verify(folder,lib):
    read,real,retired,trace,calls=evidence(folder,lib,'causal')
    after={d:r for phase,d,q,r in calls if phase=='reopen' and q['op']=='rows'}
    must(set(after)==set(ALL),'reopen')
    for owner in ROOTS:
        def records(p,role):
            return [e['data'] for e in trace if e['role']==role and e['case']==p+'-'+owner]
        writer,rx=PAIR[owner],PAIR[OTHER[owner]]
        gap,=records('resume','gap')
        fid,gid=gap['mid'],gap['gid']
        ctl,msg=records('ahead','exchange')
        held,=records('hold','boundary')
        must(held['posts'][0]['status'] is None and held['posts'][0]['id'] in ctl['ids'] and
             fid in msg['ids'] and fid in after[rx]['received'],'boundary')
        sent=[r['sent'] for p,d,q,r in calls if p=='ahead-'+owner and d==writer][-1]
        must(all(sent[k][1]!='replicated' for k in ctl['ids']) and
             all(sent[k][1]=='replicated' for k in msg['ids']),'order')
        starts=records('gap','start')
        again=[s for s in records('resume','start') if s['actor']==rx]
        must(starts==again and len(again)==1 and not again[0]['fresh'],'restart')
        persisted,=[r for p,t,q,r in calls if p=='resume-'+owner and q.get('gap') and t==rx]
        must(persisted['queued']==[fid] and not any(m[0]==gap['marker'] for m in persisted['messages']),'queue')
        pending=[r['sent'][fid][2] for p,d,q,r in calls if p=='resume-'+owner and d==writer]
        if real and rx.endswith('-A'):
            r,=[r for p,d,q,r in calls if p=='gap-'+owner and q['op']=='pull']
            must(r['sync']['deferred_remaining']==1 and fid not in r['received'] and
                 not any(m[0]==gap['marker'] for m in r['messages']) and pending[0]=='pending','pending')
        else:
            hit,=records('gap','boundary')
            must(hit['posts']==[dict(id=fid,status=200)] and 'deferred' in pending,'deferred')
        for d,r in after.items():
            old=[s for p,t,q,s in calls if p=='create-'+owner and t==d and q['op']=='rows'][-1]
            g=r['groups'][gid]
            must(g['name']=='late-'+owner and g['epoch']==old['groups'][gid]['epoch']+1 and
                 g['log']==after[owner]['groups'][gid]['log'] and
                 sum(m['text']==gap['marker'] for m in r['rows'])==1,'final')
    replicas,audit,sent=transport(folder,lib,read,trace,after,roots=START)
    codes=Counter(e['data']['status'] for e in trace if 'http' in e['data'])
    must(len(sent)==40 and max(codes)<500,'traffic')
    return dict(real=real,scenario='causal',signed=len(sent),replicas=replicas,head=audit['head'],
        gaps=2,statuses=dict(codes),trace=ev.sha(folder/'trace.jsonl'),
        end=retired['at'],formal_case_passed=False)


if __name__=='__main__':report(verify)
