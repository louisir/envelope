"""Review MD-11 without relying on command success or on the runner's totals."""
from hashlib import sha256
from guarded_review import evidence, transport, must, report, ev, Counter, Path
from snapshot100 import LABELS, ROOTS, PAIR, OTHER, FILES


def verify(folder,lib):
    read,real,retired,trace,calls=evidence(folder,lib,'snapshot100')
    sources=read('candidate')['extra']
    must(set(FILES)<={Path(k).name for k in sources},'source list')
    for k,h in sources.items():
        must(ev.sha(Path(__file__).resolve().parents[3]/k)==h,'changed '+k)
    def states(case):
        return {d:r for p,d,q,r in calls if p==case and q['op']=='rows'}
    restart,final=states('restart'),states('reopen')
    must(set(restart)==set(final)==set(LABELS),'clients')
    replicas,audit,sent=transport(folder,lib,read,trace,final)
    sizes={e['data']['actor']:e['data']['utf8'] for e in trace if e['role']=='package_measurement' and e['data']['encrypted']}
    must(set(sizes)==set(ROOTS) and min(sizes.values())>10000, 'completion packages')
    def texts(case):
        return {m for p,d,q,r in calls if p==case and q['op']=='text' for m in q['texts']}
    old,new=texts('before-link'),texts('restart')
    must(len(old)==2 and len(new)==4 and old.isdisjoint(new),'markers')
    files=set()
    for p,d,q,r in calls:
        if q['op']=='file':
            seed=q['seed']
            must(p=='before-link' and q['size']==8192,'file')
            files.add(sha256(bytes((i*73+ord(seed[i%32]))&255 for i in range(8192))).hexdigest())
    must(len(files)==2,'attachments')
    for d in ROOTS:
        snapshots=[r['contacts'] for p,t,q,r in calls if t==d and q['op']=='add']
        last,=[r['contacts'] for p,t,q,r in calls if t==d and q['op']=='delete']
        must([len(v) for v in snapshots]==list(range(1,102)),'individual additions')
        deleted,=set(snapshots[-1])-set(last)
        must(snapshots[-1][deleted]=='备注-'+d+'-99' and len(last)==100 and
             set(last.values())=={'peer-'+d,*('备注-'+d+'-'+str(i) for i in range(99))} and
             last[final[OTHER[d]]['account']]=='peer-'+d,'snapshot contents')
        for t in (d,PAIR[d]):
            for rows,extra in ((restart,set()),(final,new)):
                r=rows[t]
                must(r['contacts']==last and r['primary']==(t==d) and r['roster']==final[d]['roster'],'binding')
                messages=r['rows']
                must(len(messages)==len(extra)+(4 if t==d else 0) and
                     {x['hash'] for x in messages if x.get('hash')}==(files if t==d else set()) and
                     {x['text'] for x in messages if not x.get('hash')}==extra.union(old if t==d else set()),'history scope')
    must(len(sent)==16,'signed copies')
    codes=Counter(e['data']['status'] for e in trace if 'http' in e['data'])
    return dict(real=real,scenario='snapshot100',signed=len(sent),replicas=replicas,head=audit['head'],
                contacts_per_account=100,removed_per_account=1,package_bytes=sizes,statuses=dict(codes),
                trace=ev.sha(folder/'trace.jsonl'),end=retired['at'],formal_case_passed=False)


if __name__=='__main__':
    report(verify)
