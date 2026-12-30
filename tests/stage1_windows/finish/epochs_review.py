"""Independently match group epochs, packages, messages and replicated delivery."""
from hashlib import sha256
from guarded_review import evidence, transport, must, report, Counter, ev, Path
from epochs import ACCOUNTS, SLOTS, GUESTS, ROOTS, PAIR, OTHER, POLICIES, FILES


def verify(folder, lib):
    read, real, retired, trace, calls = evidence(folder, lib, 'epochs')
    candidate = read('candidate')
    root = Path(__file__).resolve().parents[3]
    for key, digest in candidate['extra'].items():
        must(ev.sha(root/key) == digest, 'source drift '+key)
    must(set(FILES) <= {Path(p).name for p in candidate['extra']}, 'missing scenario sources')
    final = {d:r for p,d,q,r in calls if p=='reopen' and q['op']=='rows'}
    must(set(final)==set(SLOTS), 'reopen')
    replicas, audit, sent = transport(folder, lib, read, trace, final, roots=ACCOUNTS)
    groups = set()
    seen = set()
    outcomes = Counter()
    for owner in ROOTS:
        peer = OTHER[owner]
        removed = (peer, PAIR[peer])
        for policy in POLICIES:
            suffix = policy+'-'+owner
            before, after = 'before-'+suffix, 'after-'+suffix
            turns = [e['data'] for e in trace if e['role']=='group_turn' and e['case'] in (before,after)]
            must([x['kind'] for x in turns] == ['create']+['accept']*3+['text','file','remove','text','file'], 'turns')
            gid = turns[0]['gid']
            must(gid not in groups and all(x['gid']==gid for x in turns), 'group identity')
            groups.add(gid)
            prior = next(r['groups'][gid] for p,d,q,r in calls if p==before and d==owner and q['op']=='rows'
                         and gid in r['groups'] and r['groups'][gid]['active'] and
                         all(v=='active' for v in r['groups'][gid]['members'].values()))
            expected = {final[t]['account']: 'removed' if t==peer else 'active' for t in ACCOUNTS}
            for t, r in final.items():
                g = r['groups'][gid]
                must(g['members']==expected and g['epoch']==prior['epoch']+1 and
                     g['log']==final[owner]['groups'][gid]['log'] and g['log'][:-1]==prior['log'], 'epoch')
            for phase, targets in ((before,set(SLOTS)),(after,set(SLOTS)-set(removed))):
                batch = [e['data'] for e in trace if e['role']=='group_turn' and e['case']==phase]
                for x in batch:
                    if x['kind'] not in ('text','file'): continue
                    must(set(x['targets'])==targets-{owner} and x['actor']==owner, 'online recipients')
                    seed=x['marker']
                    key=seed if x['kind']=='text' else sha256(bytes((i*73+ord(seed[i%32]))&255 for i in range(8192))).hexdigest()
                    for t,r in final.items():
                        must(sum(m['conversation']==gid and (m.get('hash') or m['text'])==key
                                 for m in r['rows'])==int(t in targets), 'durable content')
                denied=[(d,q['kind']) for p,d,q,r in calls if p==phase and 'denied' in r]
                must(denied==([(peer,'text'),(peer,'file')] if phase==before else [(t,'text') for t in removed]), 'inactive send')
                sealed=[(q['kind'],r['wire_hash']) for p,d,q,r in calls if p==phase and d==owner
                        and q.get('kind') in ('seal','sealtext')]
                must([x[0] for x in sealed]==['sealtext','seal'], 'package types')
                for _,digest in sealed:
                    must(digest not in seen,'reused wire')
                    seen.add(digest)
                    observed=[(p,d,r['outcome']) for p,d,q,r in calls if q['op']=='open' and q['wire_hash']==digest]
                    wanted=([(before,GUESTS[0],'ok')]+[(after,t,'rejected') for t in (*removed,*GUESTS)]
                            if phase==before else [(after,t,'rejected') for t in removed]+
                            [(after,t,v) for t in GUESTS for v in ('ok','rejected')])
                    must(observed==wanted,'sealed outcomes')
                    outcomes.update(v for _,_,v in observed)
    must(len(sent)==246 and len(groups)==6 and len(seen)==24 and
         outcomes==Counter(ok=36,rejected=96),'total')
    codes=Counter(e['data']['status'] for e in trace if 'http' in e['data'])
    return dict(real=real,scenario='epochs',signed=len(sent),replicas=replicas,head=audit['head'],
        groups=len(groups),denied=24,packages=len(seen),outcomes=dict(outcomes),statuses=dict(codes),
        trace=ev.sha(folder/'trace.jsonl'),end=retired['at'],formal_case_passed=False)


if __name__=='__main__':
    report(verify)
