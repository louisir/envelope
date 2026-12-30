"""Check device resource samples separately from signed transfer evidence."""
from guarded_review import evidence, report, must
from guarded_review import ev, verify_transport, Counter, ALL
from hashlib import sha256


def verify(folder,lib):
    read,real,retired,trace,calls=evidence(folder,lib,'phone_load')
    http=[e['data'] for e in trace if 'http' in e['data']]
    first,=[i for i,e in enumerate(trace) if e['data'].get('status')==403]
    lookup,publish=trace[first:first+2]
    must(lookup['case']==publish['case']=='enroll' and lookup['role']==publish['role']=='U-A'
         and lookup['data']['http']=='/v2/accounts/devices/lookup'
         and publish['data']['http']=='/v2/accounts/devices' and publish['data']['status']==200
         and all(e is lookup['data'] or e['status']==200 or
                 (e['status']==409 and e['http'].endswith('/register')) for e in http),'unexpected transport response')
    must(sum(e['http'].endswith('/envelopes') and e['status']==200 for e in http)==384,'store count')
    observed={e['data']['actor']:e['data']['items'] for e in trace if e['role']=='observed_results'}
    must(set(observed)==ALL-{'U-W'},'receivers')
    counts={}
    result_ids=set()
    for d,items in observed.items():
        seq={}
        for item in items:
            must(item['status']==200 and item['rid'] not in result_ids,'result retry')
            result_ids.add(item['rid'])
            seq.setdefault(item['id'],[]).append(item['outcome'])
        must(len(seq)==128 and all(v in (['delivered'],['deferred','delivered']) for v in seq.values()),'result order')
        counts[d]=dict(deferred=len(items)-128,delivered=len(seq))
        replies=[r for p,t,q,r in calls if p=='receive-'+d and t==d and q['op']=='pull']
        must(set(replies[-1]['received'])==set(seq) and all(
            not r['messages'] or (len(r['messages'])==1 and len(r['received'])==128) for r in replies),'completion')
    must(sum(e['http'].endswith('/results') and e['status']==200 for e in http)==len(result_ids),'result count')
    after={e['role']:e['data']['reply'] for e in trace if e['case']=='reopen' and 'reply' in e['data']}
    source,=[e['data'] for e in trace if e['role']=='source']
    x,=[e['data'] for e in trace if e['role']=='exchange']
    sender=source['actor']
    must(set(after)==ALL and x['actor']==sender and len(x['ids'])==384,'fanout')
    expected=[after[t]['key'] for t in ALL-{sender}]
    targets=dict.fromkeys(x['ids'],after[sender]['key'])
    exchanges=[(x['ids'],Counter(expected*128))]
    replicas,audit,sent=verify_transport(folder,lib,read,list(after.values()),targets,exchanges,after,set())
    seed=source['seed']
    size=source['size']
    chunk=bytes((73*i+ord(seed[i%32]))&255 for i in range(256))
    want=sha256((chunk*(size//256+1))[:size]).hexdigest()
    for d,r in after.items():
        must(set(r['received'])=={i for i,k in sent.items() if k==r['key']},'inbox')
        m,=r['rows']
        must(m['hash']==want and m['size']==size and
             m['direction']==('incoming' if d[0]!=sender[0] else 'outgoing'),'file')
    result=dict(real=real,scenario='phone_load',signed=len(sent),replicas=replicas,head=audit['head'],
                size=size,sender=sender,sha256=want,verified_copies=4,
                statuses=dict(Counter(e['data']['status'] for e in trace if 'http' in e['data'])),
                end=retired['at'],trace=ev.sha(folder/'trace.jsonl'),formal_case_passed=False)
    metrics={}
    for d in ('U-A','V-A'):
        rows=[e['data'] for e in trace if e['role']=='usage' and e['case']=='receive-'+d]
        must(len(rows)>=4 and all(x['actor']==d and x['disk']['margin_bytes']>256*1024**2 and
             x['rss_kib']>0 for x in rows),'samples')
        must(all(y['elapsed']>x['elapsed'] and y['cpu_s']>=x['cpu_s'] for x,y in zip(rows,rows[1:])),'ordered')
        metrics[d]=dict(count=len(rows),peak_sample_kib=max(x['rss_kib'] for x in rows),
            elapsed_ms=rows[-1]['elapsed']-rows[0]['elapsed'],cpu_s=rows[-1]['cpu_s']-rows[0]['cpu_s'],
            volume_delta=rows[0]['disk']['free_bytes']-min(x['disk']['free_bytes'] for x in rows))
    return dict(result,resources=metrics,outcomes=counts)


if __name__=='__main__':report(verify)
