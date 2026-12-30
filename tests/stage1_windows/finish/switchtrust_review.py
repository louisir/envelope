from guarded_review import evidence, transport, must, report, Counter, ev
from switchtrust import START, ALL, LABELS, PAIR, ROOTS, OTHER, C
from hashlib import sha256


def verify(folder,lib):
    read,real,retired,trace,calls=evidence(folder,lib,'switchtrust')
    after={d:r for p,d,q,r in calls if p=='reopen' and q['op']=='rows'}
    must(set(after)==set(ALL),'devices')
    replicas,audit,sent=transport(folder,lib,read,trace,after,roots=START)
    for owner in ROOTS:
        peer=OTHER[owner]
        initial='initial-'+owner
        changed='changed-'+owner
        gid,=[r['gid'] for p,d,q,r in calls if p==initial and q.get('kind')=='create']
        for d in (owner,PAIR[owner]):
            trusted=set(after[d]['groups'][gid]['trusted'])
            must((after[C]['account'] in trusted)==(d==owner) and after[peer]['account'] not in trusted,'local trust')
        for phase,targets in ((initial,set(LABELS)),(changed,{owner,PAIR[owner],C})):
            batch=[e['data'] for e in trace if e['role']=='exchange' and e['case']==phase]
            must(len(batch)==(5 if phase==initial else 2) and
                 all(x['actor']==owner and set(x['targets'])==targets-{owner} for x in batch[-2:]),'audience')
            denials=[q['kind'] for p,d,q,r in calls if p==phase and 'denied' in r]
            must(denials==(['text','file','seal','sealtext'] if phase==initial else ['text']),'denials')
            for p,d,q,r in calls:
                if p!=phase or q.get('kind') not in ('text','file','seal','sealtext') or 'denied' in r:continue
                kind=q['kind']
                if kind.startswith('seal'):
                    outcomes=[(t,z['outcome']) for a,t,y,z in calls if a==phase and y['op']=='open' and y['wire_hash']==r['wire_hash']]
                    must(outcomes==[(t,v) for t in (peer,PAIR[peer],C) for v in
                         (['ok','rejected'] if t in targets else ['rejected'])],'sealed audience')
                else:
                    seed=q['value']
                    item=seed if kind=='text' else sha256(bytes((i*73+ord(seed[i%32]))&255 for i in range(8192))).hexdigest()
                    for t in ALL:
                        must(sum(m['conversation']==gid and (m.get('hash') or m['text'])==item for m in
                                 after[t]['rows'])==int(t in targets),'durable audience')
    codes=Counter(e['data']['status'] for e in trace if 'http' in e['data'])
    must(len(sent)==44 and max(codes)<500,'delivery')
    return dict(real=real,scenario='switchtrust',signed=len(sent),replicas=replicas,head=audit['head'],
        denials=10,opened=12,statuses=dict(codes),trace=ev.sha(folder/'trace.jsonl'),
        end=retired['at'],formal_case_passed=False)


if __name__=='__main__':report(verify)

