from hashlib import sha256
from guarded_review import evidence, verify_transport, report, must, Counter, ev, ALL


def verify(folder,lib):
    read,real,retired,trace,calls=evidence(folder,lib,'pieces')
    after={d:r for phase,d,q,r in calls if phase=='reopen' and q['op']=='rows'}
    must(set(after)==ALL,'reopen')
    source,=[q for p,t,q,r in calls if t=='V-W' and q['op']=='file']
    seed,size=source['seed'],source['size']
    must(size==524289,'size')
    chunk=bytes((73*i+ord(seed[i%32]))&255 for i in range(256))
    digest=sha256((chunk*(size//256+1))[:size]).hexdigest()
    for d,r in after.items():
        row,=r['rows']
        must(row['hash']==digest and row['size']==size and
             row['direction']==('outgoing' if d.startswith('V') else 'incoming'),'reassembly')
    for d in ('U-A','U-W'):
        events=[e['data'] for e in trace if e['role']=='fragment' and e['data']['actor']==d]
        must([x['mode'] for x in events]==['tail','repeat','fill'],'phases')
        tail,head=events[0]['ids']
        must(all(x['ids']==[tail,head] and x['sizes'][0]<100000<x['sizes'][1] for x in events) and
             [x['shown'] for x in events]==[tail,tail,head],'selection')
        starts=[e['data'] for e in trace if e['role']=='start' and e['data']['actor']==d and
                e['case'] in ('tail','repeat','fill','reopen')]
        must(len(starts)==4 and len({x['store'] for x in starts})==1 and not any(x['fresh'] for x in starts),'restart')
        for phase in ('tail','repeat'):
            r,=[r for p,t,q,r in calls if p==phase and t==d and q['op']=='pull']
            must(r['received']==[tail] and not r['messages'],'partial')
            tx,=[r['sent'] for p,t,q,r in calls if p==phase and t=='V-W' and q['op']=='poll']
            must(tx[tail][2]=='deferred' and tx[head][2]=='pending','sender')
        must(set(after[d]['received'])=={head,tail},'both parts')
    x,=[e['data'] for e in trace if e['role']=='exchange']
    keys=Counter(after[d]['key'] for d in ALL-{'V-W'})
    must(x['parts']==2 and x['source']==after['V-W']['key'] and set(x['targets'])==ALL-{'V-W'} and
         Counter(x['keys'])==keys and len(set(x['ids']))==6,'three recipients times two parts')
    replicas,audit,sent=verify_transport(folder,lib,read,list(after.values()),
        dict.fromkeys(x['ids'],x['source']),[(x['ids'],keys+keys)],after,set())
    for d,r in after.items():
        must(set(r['received'])=={i for i,k in sent.items() if k==r['key']},'client receipts')
    codes=Counter(e['data']['status'] for e in trace if 'http' in e['data'])
    must(len(sent)==6 and max(codes)<500,'traffic')
    return dict(real=real,scenario='pieces',signed=len(sent),replicas=replicas,head=audit['head'],sha256=digest,
        statuses=dict(codes),trace=ev.sha(folder/'trace.jsonl'),end=retired['at'],formal_case_passed=False)


if __name__=='__main__':report(verify)
