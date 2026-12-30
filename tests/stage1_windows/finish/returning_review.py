"""Verify the two offline senders, event history and post-removal recipients."""
from hashlib import sha256
from guarded_review import evidence, transport, must, report, Counter, ev, Path
from returning import ACCOUNTS, SLOTS, GUESTS, ROOTS, PAIR, OTHER, POLICIES, FILES


def verify(folder,lib):
    read,real,retired,trace,calls = evidence(folder,lib,'returning')
    extra = read('candidate')['extra']
    must(set(FILES)<={Path(p).name for p in extra},'inventory')
    for k,h in extra.items():
        must(ev.sha(Path(__file__).resolve().parents[3]/k)==h,'changed '+k)
    final = {d:r for p,d,q,r in calls if p=='reopen' and q['op']=='rows'}
    must(set(final)==set(SLOTS),'reopen')
    replicas,audit,sent = transport(folder,lib,read,trace,final,roots=ACCOUNTS)
    kept,removed = GUESTS
    seen,packages = set(),set()
    for owner in ROOTS:
        peer = OTHER[owner]
        away = {peer,PAIR[peer]}
        start, stop, back = 'start-'+owner,'away-'+owner,'return-'+owner
        must({e['data']['actor'] for e in trace if e['case']==stop and e['role']=='start'}==set(SLOTS)-away,'offline')
        ids = {i for e in trace if e['case']==stop and e['role']=='exchange' for i in e['data']['ids']}
        statuses = [r['sent'] for p,d,q,r in calls if p==stop and d==owner and q['op']=='poll'][-1]
        gone = {final[t]['key'] for t in away}
        must(len(ids)==15 and sum(sent[i] in gone for i in ids)==6 and
             all((statuses[i][2]=='delivered')==(sent[i] not in gone) for i in ids),'premature delivery')
        groups = [(q['policy'],r['gid']) for p,d,q,r in calls if p==start and q.get('kind')=='create']
        must([p for p,g in groups]==list(POLICIES),'policies')
        for policy,gid in groups:
            must(gid not in seen,'repeated group')
            seen.add(gid)
            for d in SLOTS:
                snapshots = [r['groups'][gid] for p,t,q,r in calls if p==back and d==t and q['op']=='rows']
                if d in away:
                    prior = snapshots.pop(0)
                    must(prior['members'][final[removed]['account']]=='active' and
                         prior['log']==final[owner]['groups'][gid]['log'][:-1], 'saved older group')
                    if d==peer and policy=='verified':
                        must(final[removed]['account'] in prior['trusted'], 'previous trust')
                end = final[d]['groups'][gid]
                must(end['log']==snapshots[0]['log']==final[owner]['groups'][gid]['log'] and
                     end['epoch']==len(end['log']) and end['members']=={
                        final[t]['account']:'removed' if t==removed else 'active' for t in ACCOUNTS},'convergence')
            turns = [e['data'] for e in trace if e['role']=='group_turn' and e['case']==back and e['data']['gid']==gid]
            must([t['kind'] for t in turns]==['text','file'],'kinds')
            for turn in turns:
                must(turn['actor']==peer and set(turn['targets'])==set(SLOTS)-{peer,removed},'recipient set')
                seed = turn['marker']
                value = seed if turn['kind']=='text' else sha256(bytes(
                    (i*73+ord(seed[i%32]))&255 for i in range(8192))).hexdigest()
                for t,r in final.items():
                    must(sum(m['conversation']==gid and (m.get('hash') or m['text'])==value
                             for m in r['rows'])==int(t!=removed),'file or text')
            sealed = [(q['kind'],r['wire_hash']) for p,d,q,r in calls if p==back and d==peer and
                      q.get('gid')==gid and q.get('kind') in ('seal','sealtext')]
            must([k for k,h in sealed]==['sealtext','seal'],'sealed types')
            for kind,h in sealed:
                must(h not in packages,'package reuse')
                packages.add(h)
                must([(d,r['outcome']) for p,d,q,r in calls if p==back and q['op']=='open' and
                      q['wire_hash']==h]==[(removed,'rejected'),(kept,'ok')],'sealed audience')
    must(len(sent)==198 and len(packages)==12 and len(seen)==6,'inventory')
    codes = Counter(e['data']['status'] for e in trace if 'http' in e['data'])
    return dict(real=real,scenario='returning',signed=len(sent),replicas=replicas,head=audit['head'],
                groups=len(seen),packages=len(packages),offline=12,statuses=dict(codes),
                trace=ev.sha(folder/'trace.jsonl'),end=retired['at'],formal_case_passed=False)


if __name__=='__main__':
    report(verify)
