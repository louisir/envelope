"""Check D7's constrained-core run against the U-W D4 transport contract."""
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'backlog/check'))
from verify import verify, ev, must


def review(folder,library):
    proof=verify(folder,library)
    pressure=ev.read(folder/'pressure.json')
    candidate=ev.read(folder/'candidate.json')
    root=Path(__file__).resolve().parents[4]
    must(all(ev.sha(root/name)==checksum for name,checksum in candidate['extra'].items()),'extra source')
    must(proof['real'] and proof['offline']==['U-W'] and proof['verified']==672,'matrix')
    must(pressure['logical']>=8 and pressure['busy']>=95 and pressure['seconds']>0,'pressure')
    events=[ev.loads(line) for line in (folder/'trace.jsonl').read_text('utf8').splitlines()]
    results=[x['data']['status'] for x in events if x['data'].get('http','').endswith('/results')]
    must(results==[200]*672 and all(int(k)<500 for k in proof['statuses']),'result status')
    log=(folder/'relay.log').read_text('utf8')
    must(all(log.count(f'D7 dropped result response point {n}')==1 for n in (1,3,5)),'faults')
    phase=[x for x in events if x['case']=='restore-U-W']
    calls=[x['mono'] for x in phase if x['role']=='command' and x['data']['op']=='pull']
    reports=[x for x in phase if x['role']=='U-W' and 'reply' in x['data']]
    hundred=next(x['data']['elapsed_ms'] for x in phase if x['data'].get('committed')==100)
    first_all=next(x['data']['elapsed_ms'] for x in phase if x['data'].get('committed')==220)
    end=(reports[-1]['mono']-calls[0])//10**6
    p=proof['catchup']['U-W']
    must(0<hundred<=p['elapsed_ms']<=first_all and len(calls)==len(reports)-1,'observation order')
    must(p['acknowledged']==p['recovered']==220 and reports[-1]['data']['reply']['sync']['Pulled']==0,'empty')
    proof.update(signed_posts=len(results),pressure=pressure,first100_ms=hundred,
                 next_poll_observed_220_ms=first_all,empty_ms=end,within_10s=hundred<=10000,
                 formal_case_passed=False)
    return proof


if __name__=='__main__':
    folder,lib=map(Path,sys.argv[1:])
    result=review(folder,lib)
    ev.write_new(folder/'pressure-verified.json',result)
    print(result['first100_ms'],result['catchup'],result['empty_ms'],result['signed_posts'])

