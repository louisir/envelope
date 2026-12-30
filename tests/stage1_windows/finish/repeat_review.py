"""Recheck two independent Windows sender interruptions without pooling their evidence."""
import json
from sendcut_review import verify, Path, sys, ev, must, Counter


def main(base, library, write):
    ledger=base/'ledger-1230/index.json'
    index=ev.read(ledger)
    first=index['continuation_proofs']['waSend']
    root=Path(__file__).resolve().parents[3]
    v7=ev.read(base/'v7/freeze.json')
    must(all(ev.sha(root/k)==v for k,v in v7['source'].items()),'version')
    seen=set()
    seen_vm=set()
    digests=set()
    runs=[]
    for name in (first['run'],'v7/waSend_repeat'):
        d=base/name
        candidate=ev.read(d/'candidate.json')
        must(candidate['frozen']==v7 and candidate['scenario']=='waSend' and
             all(ev.sha(root/k)==v for k,v in candidate['extra'].items()),'controller')
        must(candidate['vm'] and candidate['vm'] not in seen_vm,'separate VM store')
        seen_vm.add(candidate['vm'])
        proof=d/'verified.json'
        if not runs:
            must(ev.sha(proof)==first['proof'],'prior proof')
        result=ev.read(proof)
        must(result==json.loads(json.dumps(verify(d,library))) and result['real'] and result['signed']==384 and
             result['sha256'] not in digests and result['sender']=='U-W','result')
        digests.add(result['sha256'])
        t=[ev.loads(row) for row in (d/'trace.jsonl').read_text('utf8').splitlines()]
        snapshots=[e['data']['reply']['sent'] for e in t if e['case']=='restart' and 'reply' in e['data']]
        ids=set(snapshots[0])
        must(len(ids)==384 and not ids & seen and all(set(s)==ids for s in snapshots),'independent IDs')
        seen.update(ids)
        local=[{k for k,v in s.items() if v[1]=='localpending'} for s in snapshots]
        must(not local[-1] and all(b<=a for a,b in zip(local,local[1:])),'confirmation regression')
        must(all(v[1] in ('localpending','replicated') for s in snapshots for v in s.values()),'storage')
        retry,=[{p['id'] for p in e['data']['posts']} for e in t if e['role']=='retried']
        must(len(retry)==3 and retry<=local[0],'resubmit')
        counts=Counter(e['role'] for e in t if e['data'].get('http','').endswith('/results')
                       and e['data']['status']==200)
        must(counts=={'U-A':128,'V-A':128,'V-W':128},'device receipts')
        runs.append(dict(run=name,proof=ev.sha(proof),trace=result['trace'],sha256=result['sha256'],
                         pending=list(map(len,local)),retried=len(retry),signed=dict(counts)))
    out=dict(ledger=ev.sha(ledger),independent=True,repeat_at_48=runs[-1]['pending'][0]==48,
             runs=runs,formal_case_passed=False)
    print([r['pending'] for r in runs],out['repeat_at_48'])
    if write:
        ev.write_new(base/'ledger-1230/sender-repeat.json',out)


if __name__=='__main__':
    main(Path(sys.argv[1]),Path(sys.argv[2]),'--write' in sys.argv[3:])
