"""Reconstruct legal electorates, intermediate states and exact recipients."""
from guarded_review import evidence, transport, must, report, Counter, ev
from ballot import MEMBERS, DEVICES, GUESTS, C, ROOTS, LABELS, OTHER, PAIR


def verify(folder,lib):
    read,real,retired,trace,calls=evidence(folder,lib,'ballot')
    after={d:r for p,d,q,r in calls if p=='reopen' and q['op']=='rows'}
    must(set(after)==set(DEVICES),'reopen')
    replicas,audit,sent=transport(folder,lib,read,trace,after,roots=MEMBERS)
    for owner in ROOTS:
        phase='elect-'+owner
        peer=OTHER[owner]
        turns=[e['data'] for e in trace if e['case']==phase and e['role']=='group_turn']
        gid=turns[0]['gid']
        actual=[(x['actor'],x['kind'],set(x['targets'])) for x in turns]
        expected=[]
        present=set(LABELS)|{C}
        def add(d,kind):expected.append((d,kind,present-{d}))
        add(owner,'create')
        add(PAIR[peer],'accept')
        add(C,'accept')
        add(owner,'rename')
        add(owner,'avatar')
        denials=[(d,q['kind']) for p,d,q,r in calls if p==phase and 'denied' in r]
        refused=[(peer,op) for op in ('text','rename','avatar','remove')]
        for n,d in enumerate(GUESTS[1:],3):
            present.add(d)
            add(owner,'invite')
            add(d,'accept')
            add(peer,'endorse')
            refused.extend([(d,'endorse'),(d,'text'),(d,'endorse'),(owner,'endorse')])
            if n>=4:
                add(C,'endorse')
                refused.append((PAIR[peer],'endorse'))
            add(d,'text')
            k=after[d]['account']
            answers=[(t,r['groups'][gid]['members'][k]) for p,t,q,r in calls if p==phase and
                     q['op']=='rows' and q.get('detail') and k in r['groups'][gid]['members']]
            for t in present:
                states=[state for actor,state in answers if actor==t]
                must(states[:(2 if n==3 else 3)]==['accepted']*(1 if n==3 else 2)+['active'],'votes')
        add(owner,'file')
        must(denials==refused and expected==actual and all(x['gid']==gid for x in turns),'control path')
        reference=None
        for d,r in after.items():
            g={k:v for k,v in r['groups'][gid].items() if k!='trusted'}
            if reference is None:reference=g
            must(g==reference and g['owner']==after[owner]['account'] and g['active'] and
                 g['epoch']==len(g['log'])==16 and g['members']=={after[t]['account']:'active' for t in MEMBERS},'final group')
            rows=[m for m in r['rows'] if m['conversation']==gid]
            count=4 if d in LABELS else 4-max(0,GUESTS.index(d)-1)
            must(len(rows)==count and len({m['id'] for m in rows})==count and
                 sum(m.get('size')==8192 for m in rows)==1,'history')
    codes=Counter(e['data']['status'] for e in trace if 'http' in e['data'])
    must(len(sent)==224 and max(codes)<500,'delivery')
    return dict(real=real,scenario='ballot',signed=len(sent),replicas=replicas,head=audit['head'],
        denials=36,thresholds=[2,3,3],statuses=dict(codes),trace=ev.sha(folder/'trace.jsonl'),
        end=retired['at'],formal_case_passed=False)


if __name__=='__main__':report(verify)

