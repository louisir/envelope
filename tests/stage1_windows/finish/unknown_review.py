"""Require four signed refusals and eighteen signed deliveries on both replicas."""
from contextlib import closing
from guarded_review import evidence, report, must, Counter, ev
from group_round import ALL, START, C
from guard_round import LABELS, ROOTS


def verify(folder,lib):
    read,real,retired,trace,calls=evidence(folder,lib,'unknown')
    after={d:r for phase,d,q,r in calls if phase=='reopen' and q['op']=='rows'}
    must(set(after)==set(ALL),'reopen')
    bad={v[0] for v in after[C]['messages']}
    must(len(bad)==2 and len(after[C]['sent'])==4,'unknown sender')
    expected={}
    for e in trace:
        if e['role']!='exchange':continue
        x=e['data']
        src=x['actor']
        keys=Counter(after[t]['key'] for t in x['targets'])
        must(x['source']==after[src]['key'] and keys==Counter(x['keys'])==
             Counter(after[src]['sent'][i][0] for i in x['ids']),'audience')
        for i in x['ids']:
            dest,_,result=after[src]['sent'][i]
            must(i not in expected and result==('rejected' if src==C else 'delivered'),'outcome')
            expected[i]=(x['source'],dest,result)
    must(len(expected)==22 and set(expected)=={i for r in after.values() for i in r['sent']},'union')
    for d in LABELS:
        z=after[d]
        must(after[C]['account'] not in z['contacts'] and len(z['rows'])==6 and
             not any(r['text'] in bad for r in z['rows']),'no import')
        mixed,=[r for p,t,q,r in calls if p=='isolate' and t==d and q['op']=='pull']
        sync=mixed['sync']
        must(sync.get('Quarantined',sync.get('quarantined'))==1 and
             sync.get('Imported',sync.get('imported'))==(1 if d in ROOTS else 2) and
             not sync.get('deferred_remaining') and len(mixed['messages'])==2,'mixed')
        must(set(z['received'])=={i for i,v in expected.items() if v[1]==z['key']},'receipt set')
        retry=next(r for p,t,q,r in calls if p=='retry' and t==d and q['op']=='pull')
        must(retry['messages']==mixed['messages'] and set(retry['received'])==set(mixed['received']),'repeat')
    audit=read('audit')
    must(audit==read('host-inventory') and audit['verified'] and audit['result_guards_verified']==22 and
         not audit['direct_ids'] and sorted(audit['ids'])==sorted(expected),'inventory')
    native=ev.NativeVerifier(lib)
    replicas={}
    prior=None
    for p in (folder/'private').rglob('*.sqlite3'):
        inv=ev.collect('server',p,p.stem,folder.name,'NET-07')
        sc=inv['scope']
        must(sc['node_id']==p.stem and sc['cluster_id']==read('relay')['config']['cluster_id']
             and int(sc['applied_index'])==audit['head'] and p.stem not in replicas,'replica')
        records={}
        for row in inv['records']:
            b,r=row['binding'],row['result']
            i=b['envelope_id']
            src,dst,outcome=expected[i]
            must(row['terminal'] and b['sender_key_id']==src and b['recipient_key_id']==dst and
                 int(r['received_at'])<int(b['not_after']) and i not in records and
                 native.call(op='verify_result',contact=row['contact'],binding=b,result=r)['outcome']==outcome,
                 'signed outcome')
            records[i]=(b,r)
        must(records.keys()==expected.keys() and (prior is None or prior==records),'both replicas')
        prior=records
        _,db=ev.db_read(p)
        with closing(db):
            must(db.execute('pragma quick_check').fetchone()[0]=='ok','database')
            guards=[ev.loads(r[0]) for r in db.execute("select value from ha_objects where kind='recipient_result'")]
            must(len(guards)==22 and {x['result']['envelope_id'] for x in guards}==expected.keys() and
                 all(x['result']==records[x['result']['envelope_id']][1] and
                 x['recipient_contact']['key_id']==expected[x['result']['envelope_id']][1] for x in guards),'results')
        replicas[p.stem]=inv['source_sha256']
    codes=Counter(e['data']['status'] for e in trace if 'http' in e['data'])
    must(set(replicas)=={'S1','S2'} and max(codes)<500,'traffic')
    return dict(real=real,scenario='unknown',signed=22,rejected=4,delivered=18,replicas=replicas,head=audit['head'],
        statuses=dict(codes),trace=ev.sha(folder/'trace.jsonl'),end=retired['at'],formal_case_passed=False)


if __name__=='__main__':report(verify)
