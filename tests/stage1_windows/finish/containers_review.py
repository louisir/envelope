"""Reconcile client histories and sanitized input digests across imports."""
from guard_round import PAIR, OTHER, ROOTS, LABELS
from guarded_review import evidence, transport, report, must, Counter, ev
from hashlib import sha256


def verify(folder,lib):
    read,real,retired,trace,calls=evidence(folder,lib,'containers')
    def snaps(phase):
        return {d:r for p,d,q,r in calls if p==phase and q['op']=='rows'}
    old=snaps('export')
    after=snaps('reopen')
    replicas,audit,sent=transport(folder,lib,read,trace,after)
    archive={d:r['wire_hash'] for p,d,q,r in calls if q['op']=='archive'}
    must(len(set(archive.values()))==4,'archives')
    for d in ROOTS:
        imported=[(q,r) for p,t,q,r in calls if t==d and q['op']=='restore']
        must([z['outcome'] for _,z in imported]==['rejected']*4+['ok'] and
             all(z['rows']==old[d]['rows'] for _,z in imported[:4]),'restore rollback')
        ids=[q['wire_hash'] for q,_ in imported]
        must(ids[0]==archive[OTHER[d]] and ids[1]==ids[-1]==archive[PAIR[d]] and
             imported[1][0]['wrong'] and len(set(ids))==4,'versions')
    for d in LABELS:
        must(len(old[d]['rows'])==8 and len(after[d]['rows'])==12 and
             len({m['id'] for m in after[d]['rows']})==12,'history count')
        samples=[(q,r) for p,t,q,r in calls if p=='seal' and t==d and q['op'] in ('sealtext','seal')]
        must(len(samples)==2,'two formats')
        for q,r in samples:
            opened=Counter((p,t,z['outcome']) for p,t,y,z in calls if y['op']=='open' and y['wire_hash']==r['wire_hash'])
            need=Counter([('open',PAIR[d],'rejected')])
            for t in (OTHER[d],PAIR[OTHER[d]]):
                need.update([('open',t,'ok'),('export',t,'rejected'),('after',t,'rejected')])
                seed=q['seed']
                item=seed if q['op']=='sealtext' else sha256(bytes(
                    (i*73+ord(seed[i%32]))&255 for i in range(q['size']))).hexdigest()
                must(sum((m.get('hash') or m['text'])==item for m in after[t]['rows'])==1,'payload')
            must(need==opened,'replay')
    outcomes=Counter(r['outcome'] for _,_,q,r in calls if q['op']=='open')
    must(outcomes=={'ok':16,'rejected':72},'imports')
    codes=Counter(e['data']['status'] for e in trace if 'http' in e['data'])
    must(len(sent)==24 and max(codes)<500,'delivery')
    return dict(real=real,scenario='containers',signed=len(sent),replicas=replicas,head=audit['head'],
                opened=16,refused=72,restore_invalid=8,restored=2,statuses=dict(codes),
                trace=ev.sha(folder/'trace.jsonl'),end=retired['at'],formal_case_passed=False)


if __name__=='__main__':report(verify)

