from contextlib import closing
from guarded_review import evidence, transport, report, must, Counter, ev, ALL


def verify(folder,lib):
    read,real,retired,trace,calls=evidence(folder,lib,'ops')
    initial=read('relay')['config']
    recovered=read('recovered')
    current=recovered['config']
    must(current['cluster_id']==initial['cluster_id'] and
         current['control_generation']==initial['control_generation'] and
         int(initial['config_epoch'])==1 and int(current['config_epoch'])==2 and
         recovered['old_config_retired'] and len(set(recovered['snapshots']))==2,'new epoch')
    for i,k in enumerate(('S1','S2')):
        a,b=initial['business_nodes'][i],current['business_nodes'][i]
        must(a['node_id']==b['node_id']==k and a['signing_public']==b['signing_public'] and
             a['node_incarnation']!=b['node_incarnation'],'replacement disk')
    must(recovered['backup_start']<=recovered['loss']<=recovered['restored']<=recovered['ready'],'time')
    after={d:r for phase,d,q,r in calls if phase=='reopen' and q['op']=='rows'}
    must(set(after)==ALL,'clients')
    replicas,audit,sent=transport(folder,lib,read,trace,after)
    must(len(sent)==27 and audit['head']>recovered['head'],'post-restoration communication')
    before=[e['data'] for e in trace if e['role']=='exchange' and e['case']=='before']
    must(len(before)==5,'original exchanges')
    pending=set(before[-1]['ids'])
    ids={i for x in before for i in x['ids']}
    must(len(ids)==15 and len(pending)==3,'pending')
    for d,r in after.items():
        must(len(r['rows'])==len({m['id'] for m in r['rows']})==9,'duplicates')
        saved,=[v for p,t,q,v in calls if p=='after' and t==d and q['op']=='state']
        must(len(saved['messages'])==(5 if d=='U-A' else 4) and not pending.intersection(saved['received']),'cursor')
    def messages(path):
        _,db=ev.db_read(path)
        with closing(db):
            rows=[ev.loads(r[0]) for r in db.execute("select value from ha_objects where kind='mailbox'")]
            return {r['binding']['envelope_id']:r for r in rows}
    originals={}
    for node in ('S1','S2'):
        src,=(folder/'private').rglob(node+'.before')
        dst,=(folder/'private').rglob(node+'.sqlite3')
        prior=messages(src)
        final=messages(dst)
        must(prior.keys()==ids and {i for i,r in prior.items() if not r['result']}==pending,'snapshot')
        must(all(r['binding']==final[i]['binding'] and (i in pending or r['result']==final[i]['result'])
                 for i,r in prior.items()),'reconciliation')
        originals[node]=ev.sha(src)
    codes=Counter(e['data']['status'] for e in trace if 'http' in e['data'])
    must(max(codes)<500,'traffic')
    return dict(real=real,scenario='ops',signed=len(sent),replicas=replicas,head=audit['head'],
        ready_ms=recovered['ready']-recovered['loss'],snapshot_head=recovered['head'],originals=originals,
        recovery=ev.sha(folder/'recovered.json'),statuses=dict(codes),trace=ev.sha(folder/'trace.jsonl'),
        end=retired['at'],formal_case_passed=False)


if __name__=='__main__':report(verify)
