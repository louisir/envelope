"""Detect trust transfers across colliding display names and check actual audiences."""
from guarded_review import evidence, transport, report, must, Counter, ev
from namesake import START, ALL, C, U, V, PAIR


def verify(folder,lib):
    read,real,retired,trace,calls=evidence(folder,lib,'namesake')
    after={d:r for phase,d,q,r in calls if phase=='reopen' and q['op']=='rows'}
    must(set(after)==set(ALL),'reopen')
    cards={d:after[d]['roster']['root_contact'] for d in START}
    original=cards[V]['key_id']
    other=cards[C]['key_id']
    must(original!=other and cards[V]['display_name']==cards[C]['display_name'],'namesake')
    for d in [U,PAIR[U]]:
        preview,=[r for phase,t,q,r in calls if t==d and q['op']=='preview']
        must(preview['contacts']=={original:'member-'+V} and preview['preview']==other,'preview')
        r=after[d]
        must(r['contacts']=={original:'member-'+V,other:'member-'+C},'no overwrite')
        if d.endswith('-W') or not real:must(r['verified']==[original],'contact trust')
        for phase in ('trust','claim','reopen'):
            snap,=[z for p,t,q,z in calls if p==phase and t==d and q['op']=='rows']
            g,=snap['groups'].values()
            must(g['policy']=='verified' and original in g['trusted'] and other not in g['trusted'],'trust drift')
        item,=[m for m in r['rows'] if m['text'].startswith('我已验证 ')]
        must(item['peer']==other and item['direction']=='incoming','message source')
    restricted=[e['data'] for e in trace if e['role']=='exchange' and e['case']=='claim' and e['data']['actor']!=C]
    must(len(restricted)==2 and all(set(e['targets'])==set(ALL)-{C,e['actor']} for e in restricted),'excluded untrusted')
    must(len(after[C]['rows'])==1 and all(len(after[t]['rows'])==2 for t in (V,PAIR[V])),'rows')
    replicas,audit,sent=transport(folder,lib,read,trace,after,roots=START)
    codes=Counter(e['data']['status'] for e in trace if 'http' in e['data'])
    must(len(sent)==21 and max(codes)<500,'delivery')
    return dict(real=real,scenario='namesake',signed=len(sent),replicas=replicas,head=audit['head'],
        pinned=2,excluded=2,statuses=dict(codes),trace=ev.sha(folder/'trace.jsonl'),
        end=retired['at'],formal_case_passed=False)


if __name__=='__main__':report(verify)
