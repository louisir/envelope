"""Verify file-level rejection by all outcomes on both SQLite replicas."""
from contextlib import closing
from hashlib import sha256
from guarded_review import evidence, report, must, Counter, ev
from group_round import ALL, C
from guard_round import HERE


def verify(folder,lib):
    read,real,retired,trace,calls=evidence(folder,lib,'badfiles')
    after={d:r for phase,d,q,r in calls if phase=='reopen' and q['op']=='rows'}
    fixture=read('sender')
    files=read('candidate')['frozen']['files']
    must(fixture['fixture']==ev.sha(HERE/'badfiles_prepare.py') and
         {k for k,v in fixture['files'].items() if files[k]!=v}=={'Envelope.Windows.Core.dll'},'isolated fixture')
    if real:must(fixture==ev.read(folder.parent/'checksum-freeze.json'),'sender freeze')
    sources=[(q,r) for phase,d,q,r in calls if phase=='queue' and d==C and q['op']=='file']
    must(set(after)==set(ALL) and [q['size'] for q,r in sources]==[8193,8194,8195],'samples')
    bad=set(sources[1][1]['sent'])
    must(len(bad)==4 and len(sources[0][1]['sent'])==2,'bad parts')
    q=sources[-1][0]
    digest=sha256(bytes((i*73+ord(q['seed'][i%32]))&255 for i in range(q['size']))).hexdigest()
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
            must(i not in expected and result==('rejected' if i in bad else 'delivered'),'outcome')
            expected[i]=(x['source'],dest,result)
    must(len(expected)==22 and set(expected)=={i for r in after.values() for i in r['sent']},'union')
    for d,r in after.items():
        must(set(r['received'])=={i for i,v in expected.items() if v[1]==r['key']},'receipts')
        if d not in ('U-A','U-W'):continue
        r0,=[r for p,t,q,r in calls if p=='receive' and t==d and q['op']=='rows']
        s=next(r['sync'] for p,t,q,r in calls if p=='receive' and t==d and q['op']=='pull')
        must(s.get('Quarantined',s.get('quarantined'))==2 and s.get('Imported',s.get('imported'))==1,'isolation')
        valid,=r0['rows']
        must(valid['hash']==digest and valid['size']==8195 and
             [m['hash'] for m in r['rows'] if m.get('hash')]==[digest],'valid file only')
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
    return dict(real=real,scenario='badfiles',sender=ev.sha(folder/'sender.json'),signed=22,rejected=4,delivered=18,replicas=replicas,head=audit['head'],
        statuses=dict(codes),trace=ev.sha(folder/'trace.jsonl'),end=retired['at'],formal_case_passed=False)


if __name__=='__main__':report(verify)


