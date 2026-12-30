"""Reconcile each message identity, payload and persisted read scope."""
from guarded_review import evidence, verify_transport, report, must, Counter, ev
from switchtrust import ALL, START, C
from guard_round import PAIR, LABELS, OTHER


def verify(folder,lib):
    read,real,retired,trace,calls=evidence(folder,lib,'readscope')
    after={d:r for p,d,q,r in calls if p=='reopen' and q['op']=='rows'}
    must(set(after)==set(ALL),'clients')
    targets={}
    exchanges=[]
    for e in trace:
        if e['role']!='exchange':continue
        x=e['data']
        d=x['actor']
        audience=set(LABELS)-{d} if x['action']=='text' and d!=C else {PAIR[d]} if d!=C else set(x['targets'])
        if d==C:must(audience in ({r,PAIR[r]} for r in START if r!=C),'extra sender')
        keys=Counter(after[t]['key'] for t in audience)
        count=4 if x['action']=='text' and d!=C else 1
        need=Counter({k:v*count for k,v in keys.items()})
        must(after[d]['key']==x['source'] and keys==Counter(x['keys']) and
             len(x['ids'])==sum(need.values()) and not targets.keys()&set(x['ids']),'fanout')
        targets.update(dict.fromkeys(x['ids'],x['source']))
        exchanges.append((x['ids'],need))
    replicas,audit,sent=verify_transport(folder,lib,read,list(after.values()),targets,exchanges,after,set(),roots=START)
    expected={d:{} for d in ALL}
    for p,d,q,r in calls:
        if q['op']!='text':continue
        for dest in ALL:
            me=after[dest]['account']
            sender=after[d]['account']
            if me not in (sender,q['key']):continue
            for body in q['texts']:
                expected[dest][body]=('outgoing',q['key']) if me==sender else ('incoming',sender)
    snapshots={}
    for phase in ('other','target','reopen'):
        for d in ALL:
            state,=[r for p,t,q,r in calls if t==d and p==phase and q['op']=='rows']
            rows=state['rows']
            actual={m['text']:(m['direction'],m['peer']) for m in rows}
            must(actual==expected[d] and len(rows)==len(actual)==(2 if d==C else 17),'payload or direction '+d)
            identity={m['text']:(m['id'],m['conversation']) for m in rows}
            must(snapshots.setdefault(d,identity)==identity and len(set(identity.values()))==len(rows),'immutable messages')
            if d==C:continue
            for m in rows:
                if m['direction']=='incoming':
                    want=phase=='reopen' or (phase=='target' and m['peer']==after[C]['account'])
                    must(m['read']==want,'wrong conversation '+phase+' '+d)
            must(len({m['conversation'] for m in rows})==2,'conversation count')
    for d in LABELS:
        for body,(mid,conversation) in snapshots[d].items():
            peer=expected[d][body][1]
            want='account:'+':'.join(sorted([after[d]['account'],peer])) if real and d.endswith('-A') else peer
            must(conversation==want and mid==snapshots[PAIR[d]][body][0],'conversation and mirror')
    codes=Counter(e['data']['status'] for e in trace if 'http' in e['data'])
    must(len(sent)==56 and max(codes)<500,'signed')
    return dict(real=real,scenario='readscope',signed=len(sent),replicas=replicas,head=audit['head'],
                bodies=18,read_updates=4,statuses=dict(codes),trace=ev.sha(folder/'trace.jsonl'),
                end=retired['at'],formal_case_passed=False)


if __name__=='__main__':report(verify)

