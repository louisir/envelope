"""Append proof of the two real follow-up cases. Rehearsals never write a result."""
from pathlib import Path
import argparse
import hashlib
import json
from resilience_ledger import HERE, ev, must, previous, check_run
from resilience_review import verify as check_busy
from reconnect_group_review import verify as initial_groups
from converge_review import verify as continued_groups


def check_groups(folder, lib):
    if any(Path(p).name=='converge.py' for p in ev.read(folder/'candidate.json')['extra']):
        return continued_groups(folder,lib)
    return initial_groups(folder,lib)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('library',type=Path)
    parser.add_argument('busy')
    parser.add_argument('groups')
    option=parser.add_mutually_exclusive_group()
    option.add_argument('--rehearse',action='store_true')
    option.add_argument('--write',action='store_true')
    arg=parser.parse_args()
    prior=HERE/'review/index.json'
    must(ev.sha(prior)=='66b61dd03b5af771187f9ee1ce6305830af41adcc23f153945d101d58a214267','original ledger')
    _,seen=previous()
    used=set()
    for key,record in ev.read(prior)['real_batches'].items():
        must(json.loads(json.dumps(check_run(HERE/key,arg.library,seen)))==record,'prior batch')
        used.add(record['vm'])
    must(len(seen)==19106,'identity set')
    fixed=HERE/'retry'
    probe=ev.read(fixed/'preflight2/candidate.json')
    results={}
    for mode,name,check,count in [('busy',arg.busy,check_busy,24),('groups',arg.groups,check_groups,142)]:
        must(Path(name).name==name and name.startswith(mode+'_'),'folder')
        folder=fixed/name
        result=check(folder,arg.library)
        must(result['real']==(not arg.rehearse) and result['signed']==count,'real and count')
        must(json.loads(json.dumps(result))==ev.read(folder/'verified.json'),'verified output')
        candidate=ev.read(folder/'candidate.json')
        if not arg.rehearse:
            must(candidate['platforms']==probe['platforms'] and candidate['frozen']==probe['frozen']
                and candidate['vm'] not in used,'frozen devices')
            used.add(candidate['vm'])
        if mode=='busy':
            must(result['mode']=='busy' and min(result['wait_ms'].values())>=990,'backoff')
        ids=ev.read(folder/'audit.json')['ids']
        must(len(ids)==len(set(ids))==count and seen.isdisjoint(ids),'duplicate identifiers')
        seen.update(ids)
        results[name]=dict(result,ids_sha256=hashlib.sha256('\n'.join(sorted(ids)).encode()).hexdigest())
    if arg.rehearse:
        print('rehearsal checked, no real results added')
        return
    dest=HERE/'review/followup.json'
    data=dict(original=ev.sha(prior),additional=len(seen)-19106,
              total=len(seen),runs=results,formal_case_passed=False)
    text=json.dumps(data,ensure_ascii=False,indent=2,sort_keys=True)+'\n'
    if arg.write:
        with dest.open('x',encoding='utf8',newline='\n') as f:f.write(text)
    must(dest.read_text('utf8')==text,'followup')
    print('additional',len(seen)-19106,'total',len(seen),ev.sha(dest))


if __name__=='__main__':main()
