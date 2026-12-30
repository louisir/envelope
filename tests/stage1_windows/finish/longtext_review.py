from guarded_review import evidence, verify_transport, report, must, Counter, ev
from guard_round import OTHER, LABELS


def verify(folder,lib):
    read,real,retired,trace,calls=evidence(folder,lib,'longtext')
    after={d:r for p,d,q,r in calls if p=='reopen' and q['op']=='rows'}
    must(set(after)==set(LABELS),'clients')
    targets={}
    exchanges=[]
    bodies={}
    for d in LABELS:
        empty=[(q,r) for p,t,q,r in calls if p=='empty' and t==d and q['op']=='text']
        must([q['texts'][0] for q,r in empty]==['','   ','\r\n\t','\u3000\u00a0'] and
             all(r['denied']==('SecureStoreException' if real and d.endswith('-A') else 'ArgumentException')
                 and not r['sent'] and not r['messages'] for q,r in empty),'denials')
        q,=[q for p,t,q,r in calls if p=='burst' and t==d and q['op']=='text']
        x,=[e['data'] for e in trace if e['role']=='exchange' and e['data']['actor']==d]
        must(q['texts']==x['texts'] and len(q['texts'])==10 and
             [len(m.encode()) for m in q['texts'][:4]]==[4095,4096,4097,32768],'samples')
        bodies.update(dict.fromkeys(q['texts'],d))
        keys=Counter({after[t]['key']:10 for t in LABELS if t!=d})
        must(x['source']==after[d]['key'] and set(x['targets'])==set(LABELS)-{d} and
             len(set(x['ids']))==len(x['ids'])==30 and targets.keys().isdisjoint(x['ids']),'audience')
        targets.update(dict.fromkeys(x['ids'],x['source']))
        exchanges.append((x['ids'],keys))
    replicas,audit,sent=verify_transport(folder,lib,read,list(after.values()),targets,exchanges,after,set())
    logical={}
    for d,r in after.items():
        must(len(r['rows'])==len({m['id'] for m in r['rows']})==len(bodies)==40 and
             {m['text'] for m in r['rows']}==set(bodies) and
             set(r['received'])=={i for i,k in sent.items() if k==r['key']},'exact history')
        for m in r['rows']:
            direction='outgoing' if bodies[m['text']][0]==d[0] else 'incoming'
            must(m['direction']==direction and m['peer']==after[OTHER[d]]['account'] and
                 logical.setdefault(m['text'],m['id'])==m['id'],'direction or id')
    codes=Counter(e['data']['status'] for e in trace if 'http' in e['data'])
    must(len(sent)==120 and max(codes)<500,'transport')
    return dict(real=real,scenario='longtext',signed=len(sent),replicas=replicas,head=audit['head'],
        denied=16,logical=40,max_bytes=32768,statuses=dict(codes),trace=ev.sha(folder/'trace.jsonl'),
        end=retired['at'],formal_case_passed=False)


if __name__=='__main__':report(verify)

