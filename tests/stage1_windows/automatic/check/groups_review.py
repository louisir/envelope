"""Verify archive rotation in addition to all D5 audience and receipt checks."""
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'history/check'))
from check_groups import ev, must, ALL, verify


def review(folder,lib):
    proof=verify(folder,lib)
    trace=[ev.loads(line) for line in (folder/'trace.jsonl').read_text('utf8').splitlines()]
    hashes=set()
    for d in ALL:
        r,=[e['data']['reply'] for e in trace if e['role']==d and e['case']=='archive'
            and e['data'].get('reply',{}).get('auto') is True]
        must(r['retained']==1,'rotation')
        hashes.update((r['wire_hash'].lower(),r['first'].lower()))
    must(len(hashes)==12 and all(len(h)==64 for h in hashes),'unique archives')
    must(not any(int(status)>=500 for status in proof['statuses']),'server error')
    proof.update(automatic_writes=12,retained=6,archive_hashes=sorted(hashes))
    return proof


if __name__=='__main__':
    folder,lib=map(Path,sys.argv[1:])
    result=review(folder,lib)
    ev.write_new(folder/'verified.json',result)
    print(result['real'],result['signed'],result['statuses'],result['rows_final'])
