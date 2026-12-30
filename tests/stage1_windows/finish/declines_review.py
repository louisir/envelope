"""Reconcile business recipients both before and after the invited account declines."""
from hashlib import sha256
from guarded_review import evidence, transport, must, report, Counter, ev, Path
from declines import ACCOUNTS, SLOTS, GUESTS, ROOTS, PAIR, OTHER, POLICIES, FILES


def verify(folder,lib):
    read, real, retired, trace, calls = evidence(folder,lib,'declines')
    extra = read('candidate')['extra']
    must(set(FILES)<={Path(p).name for p in extra},'inventory')
    for k,h in extra.items():
        must(ev.sha(Path(__file__).resolve().parents[3]/k)==h,'changed '+k)
    after = {d:r for p,d,q,r in calls if p=='reopen' and q['op']=='rows'}
    must(set(after)==set(SLOTS),'reopen')
    replicas,audit,sent = transport(folder,lib,read,trace,after,roots=ACCOUNTS)
    seen, packages = set(), set()
    for owner in ROOTS:
        peer = OTHER[owner]
        outsiders = (peer,PAIR[peer])
        members = set(SLOTS)-set(outsiders)
        for policy in POLICIES:
            phase = policy+'-'+owner
            turns = [e['data'] for e in trace if e['case']==phase and e['role']=='group_turn']
            must([x['kind'] for x in turns]==['create','accept','accept','text','file','leave','text','file']
                 and turns[5]['actor']==PAIR[peer], 'sequence')
            gid = turns[0]['gid']
            must(gid not in seen and all(x['gid']==gid for x in turns),'group')
            seen.add(gid)
            for d in SLOTS:
                history = [r['groups'][gid] for p,t,q,r in calls if p==phase and d==t and
                           q['op']=='rows' and q.get('detail')]
                end = after[d]['groups'][gid]
                must([g['members'][after[peer]['account']] for g in history]==['pending','left'] and
                     end['log']==history[1]['log']==after[owner]['groups'][gid]['log'] and
                     history[0]['log']==end['log'][:-1] and end['active'],'membership')
                if d in outsiders:
                    must(not any(row['conversation']==gid for row in after[d]['rows']),'leaked')
            for turn in (turns[3],turns[4],turns[6],turns[7]):
                must(turn['actor']==owner and set(turn['targets'])==members-{owner}, 'audience')
                seed = turn['marker']
                value = seed if turn['kind']=='text' else sha256(bytes(
                    (i*73+ord(seed[i%32]))&255 for i in range(8192))).hexdigest()
                for d,row in after.items():
                    must(sum(m['conversation']==gid and (m.get('hash') or m['text'])==value
                             for m in row['rows'])==int(d in members),'durable content')
            must([(d,q['kind']) for p,d,q,r in calls if p==phase and 'denied' in r]==
                 [(d,k) for d in outsiders for k in ('text','file')]*2,'refusals')
            sealed = [(q['kind'],r['wire_hash']) for p,d,q,r in calls if p==phase and d==owner and
                      q.get('kind') in ('seal','sealtext')]
            must([kind for kind,h in sealed]==['sealtext','seal']*2,'sealed')
            for _,h in sealed:
                must(h not in packages,'repeated package')
                packages.add(h)
                must([(d,r['outcome']) for p,d,q,r in calls if p==phase and q['op']=='open' and
                      q['wire_hash']==h]==[(d,'rejected') for d in outsiders]+[(d,'ok') for d in GUESTS],
                     'open')
    must(len(seen)==6 and len(sent)==192 and len(packages)==24,'inventory')
    codes = Counter(e['data']['status'] for e in trace if 'http' in e['data'])
    return dict(real=real,scenario='declines',signed=len(sent),replicas=replicas,head=audit['head'],
                groups=len(seen),packages=len(packages),denied=48,opened=48,refused=48,statuses=dict(codes),
                trace=ev.sha(folder/'trace.jsonl'),end=retired['at'],formal_case_passed=False)


if __name__=='__main__':
    report(verify)
