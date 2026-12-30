from guarded_review import evidence, transport, report, must, Counter, ev
from filenames import LABELS, samples
from hashlib import sha256


def verify(folder,lib):
    read,real,retired,trace,calls=evidence(folder,lib,'filenames')
    after={d:r for p,d,q,r in calls if p=='reopen' and q['op']=='rows'}
    must(set(after)==set(LABELS),'clients')
    replicas,audit,sent=transport(folder,lib,read,trace,after)
    expected={}
    for d in LABELS:
        items=[(q,r) for p,t,q,r in calls if t==d and q['op']=='file']
        cases=samples(real and d.endswith('-A'))
        must([q['sampleName'] for q,r in items]==[raw for raw,_ in cases],'names')
        for (q,r),(_,label) in zip(items,cases):
            key=sha256(bytes((i*73+ord(q['seed'][i%32]))&255 for i in range(8209))).hexdigest()
            must(r['source']==key and key not in expected,'source')
            expected[key]=label
    stable={}
    for d,r in after.items():
        rows=r['rows']
        must(len(rows)==len(expected)==len({m['id'] for m in rows})==len({m['fileId'] for m in rows})
             and set(expected)=={m['hash'] for m in rows},'independent files')
        for m in rows:
            key=m['hash']
            must(m['size']==8209 and stable.setdefault(key,m['id'])==m['id'] and
                 m['text']=='文件：'+expected[key],'name change or corruption '+d)
    codes=Counter(e['data']['status'] for e in trace if 'http' in e['data'])
    must(len(sent)==3*len(expected) and max(codes)<500,'transport')
    return dict(real=real,scenario='filenames',signed=len(sent),replicas=replicas,head=audit['head'],
        files=len(expected),statuses=dict(codes),trace=ev.sha(folder/'trace.jsonl'),
        end=retired['at'],formal_case_passed=False)


if __name__=='__main__':report(verify)

