"""Review one revision across isolated runs. A local rehearsal cannot update totals."""
import argparse
import hashlib
import json
from pathlib import Path
from resilience_ledger import HERE, ev, must, previous, check_run
from resilience_review import verify as busy
from reconnect_group_review import verify as initial_groups
from converge_review import verify as continued_groups
from epochs_review import verify as epochs
from snapshot100_review import verify as snapshot100
from joined_review import verify as joined
from joined_run import CASES


def groups(folder, lib):
    if any(Path(p).name=='converge.py' for p in ev.read(folder/'candidate.json')['extra']):
        return continued_groups(folder,lib)
    return initial_groups(folder,lib)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('library', type=Path)
    parser.add_argument('folders', nargs='+')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--rehearse', action='store_true')
    mode.add_argument('--write', action='store_true')
    args = parser.parse_args()
    checks = {'busy':(24, busy), 'groups':(142, groups), 'epochs':(246, epochs),
              'snapshot100':(16, snapshot100),
              **{name:(count, joined) for name,count in CASES.items()}}
    selected = {n.rpartition('_')[0]: n for n in args.folders}
    must(set(selected)==set(checks) and len(args.folders)==len(selected), 'one run per case')
    review = HERE/'review'
    root = HERE/'retry'
    prior = review/'index.json'
    must(ev.sha(prior)=='66b61dd03b5af771187f9ee1ce6305830af41adcc23f153945d101d58a214267','baseline')
    _, seen = previous()
    used = set()
    for key, record in ev.read(prior)['real_batches'].items():
        must(json.loads(json.dumps(check_run(HERE/key,args.library,seen)))==record,'prior run')
        used.add(record['vm'])
    must(len(seen)==19106,'identity set')
    probe = ev.read(root/'preflight2/candidate.json')
    results = {}
    for name, (count, verify) in checks.items():
        base = selected[name]
        must(Path(base).name==base,'folder')
        folder = root/base
        result = verify(folder,args.library)
        must(result['real']==(not args.rehearse) and result['signed']==count, 'device mode or count')
        must(json.loads(json.dumps(result))==ev.read(folder/'verified.json'), 'changed evidence')
        candidate = ev.read(folder/'candidate.json')
        if not args.rehearse:
            must(candidate['platforms']==probe['platforms'] and candidate['frozen']==probe['frozen']
                 and candidate['vm'] not in used,'candidate mismatch')
            used.add(candidate['vm'])
        if name=='busy':
            must(result['mode']=='busy' and min(result['wait_ms'].values())>=990,'wait')
        ids=ev.read(folder/'audit.json')['ids']
        must(len(ids)==len(set(ids))==count and seen.isdisjoint(ids),'duplicate IDs')
        seen.update(ids)
        result=dict(result,ids_sha256=hashlib.sha256('\n'.join(sorted(ids)).encode()).hexdigest())
        results[base]=result
    if args.rehearse:
        print('host-only review, nothing appended', len(results))
        return
    prior_two = review/'followup.json'
    first = ev.read(prior_two)
    must(first['original']==ev.sha(prior) and first['total']==19272 and
         first['runs']==json.loads(json.dumps({selected[n]:results[selected[n]] for n in ('busy','groups')})),
         'missing or changed followup')
    report=dict(previous=ev.sha(prior_two), additional=len(seen)-first['total'], total=len(seen),
                current_candidate=sum(x['signed'] for x in results.values()), runs=results,
                formal_case_passed=False)
    dest = review/'joined.json'
    content = json.dumps(report,ensure_ascii=False,sort_keys=True,indent=2)+'\n'
    if args.write:
        with dest.open('x',encoding='utf8',newline='\n') as f:
            f.write(content)
    must(dest.read_text('utf8')==content,'joined evidence')
    print('additional',report['additional'],'total',len(seen),ev.sha(dest))


if __name__=='__main__':
    main()
