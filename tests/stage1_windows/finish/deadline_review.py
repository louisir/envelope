from contextlib import closing
from guarded_review import evidence, transport, report, must, Counter, ev, ALL


def verify(folder,lib):
    read,real,retired,trace,calls=evidence(folder,lib,'deadline')
    after={d:r for phase,d,q,r in calls if phase=='reopen' and q['op']=='rows'}
    replicas,audit,sent=transport(folder,lib,read,trace,after)
    must(set(after)==ALL and len(sent)==6 and all(len(r['rows'])==2 for r in after.values()),'rows')
    for d in ('U-A','U-W'):
        events=[e for e in trace if e['role']=='deadline' and e['data']['actor']==d]
        event,=events
        record=event['data']
        must(event['case']=='lost-'+d and record['id'] in after[d]['sent'] and record['status']==200 and
             record['expiry']-record['start']==604800000,'seven days')
        restarted=[r['sent'][record['id']] for phase,t,q,r in calls if phase=='resume-'+d and t==d]
        must(restarted[0][1]!='replicated' and restarted[-1][1:] == ['replicated','delivered'],'restart')
        for e in events:
            p=e['case']
            hit,=[t['data'] for t in trace if t['role']=='boundary' and t['case']==p]
            must(hit['posts']==[dict(id=e['data']['id'],status=200)] and
                 any(t['case']==p and t['data'].get('aborted') and t['data'].get('stopped') for t in trace),'cut')
        for path in (folder/'private').rglob('*.sqlite3'):
            _,db=ev.db_read(path)
            with closing(db):
                rows=[ev.loads(r[0]) for r in db.execute("select value from ha_objects where kind='mailbox'")]
            row,=[r for r in rows if r['binding']['envelope_id']==record['id']]
            must(int(row['created_at'])==record['start'] and int(row['binding']['not_after'])==record['expiry'],'store')
    codes=Counter(e['data']['status'] for e in trace if 'http' in e['data'])
    must(max(codes)<500,'traffic')
    return dict(real=real,scenario='deadline',signed=len(sent),replicas=replicas,head=audit['head'],
        unchanged=2,statuses=dict(codes),trace=ev.sha(folder/'trace.jsonl'),end=retired['at'],formal_case_passed=False)


if __name__=='__main__':report(verify)
