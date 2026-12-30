"""Independent retired-batch checks. Reuse the full private archive verifier."""
import json
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'history/check'))
from check_history import verify, ev, must, ALL


def review(folder, library):
    result=verify(folder,library)
    must(not any(int(status)>=500 for status in result['statuses']),'server error')
    must(result['signed']==30,'receipts')
    trace=[ev.loads(line) for line in (folder/'trace.jsonl').read_text('utf8').splitlines()]
    hashes=[]
    for device in ALL:
        record,=[e['data']['reply'] for e in trace if e['role']==device and e['case']=='archive'
                 and e['data'].get('reply',{}).get('auto') is True]
        must(record['retained']==1,'retention')
        hashes.extend([record['first'].lower(),record['wire_hash'].lower()])
    must(len(set(hashes))==8 and all(len(h)==64 for h in hashes),'two independent archives per client')
    pressure=ev.read(folder/'pressure.json')
    log=(folder/'relay.log').read_text('utf8')
    for n in [1,3,5]:
        must(log.count('D7 dropped result response point '+str(n))==1,'fault coverage')
    must(pressure['logical']>=8 and pressure['seconds']>0 and pressure['busy']>=95,'isolated contention')
    result.update(archive_exports=len(hashes),retained=4,distinct_archives=hashes,pressure=pressure,
                  faults=['before_inbox','after_inbox','after_commit'],relay_log_sha256=ev.sha(folder/'relay.log'))
    return result


if __name__=='__main__':
    folder,library=map(Path,sys.argv[1:])
    result=review(folder,library)
    ev.write_new(folder/'verified.json',result)
    print(result['real'],result['pressure'],result['statuses'],result['signed'])

