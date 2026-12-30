"""Independently check only the targeted Android portable backup repair."""
import json
import sys
from pathlib import Path
from check_files import verify


def check_backup(folder,keys,trace,turns,table,replicas,must):
    must(verify.ev.read(folder/'devices.json')['real'],'physical devices')
    must([t['action'] for t in turns]==['create','accept','accept','accept','text'],'scope')
    gid=turns[0]['id']
    must(all(t['id']==gid for t in turns),'group')
    (text,)=[e['data']['text'] for e in trace if e['role']=='command' and e['data']['op']=='text']
    proof={}
    for d in ('U-A','V-A'):
        replies=[e['data']['reply'] for e in trace if e['role']==d and 'reply' in e['data']]
        commands=[e['data'] for e in trace if e['role']=='command' and e['data']['actor']==d]
        must(len(commands)==len(replies) and all(v['seq']==i for i,v in enumerate(replies)),'sequence')
        (r,)=[v for v in replies if 'before' in v]
        cmd=commands[r['seq']]
        must(cmd['op']=='backup5' and cmd['marker']==text and cmd['groupId']==gid,'source')
        group=replies[-1]['group']
        must(group['id']==gid and [row[:2] for row in group['texts']]==[[text,'incoming']],'original')
        events=group['events']
        must(sorted(e[1] for e in events)==sorted(['group_invite','group_message']+['member_accepted']*3),'events')
        controls=sorted(e[0] for e in events if e[1]!='group_message')
        must(r['markerExcluded'] is True and sorted(r['payloadEvents'])==sorted(r['storedEvents'])==
             r['before']['events']==controls,'message event in backup')
        must(r['before']==r['after'] and r['before']['groups']==[gid] and
             sorted(r['before']['contacts'])==sorted(keys[t] for t in keys if t!=d) and
             r['key']==r['recovered']==keys[d] and set(r['denials'])=={'wrong','corrupt'} and
             r['rows']==replies[r['seq']-1]['rows'] and not r['restoredRows'] and
             r['contents']['messages'] is False and r['contents']['file_cache'] is False,'restore')
        proof[d]=dict(controls=controls,encrypted_sha256=r['encrypted'],marker_excluded=True)
    must(proof['U-A']['controls']==proof['V-A']['controls'],'group agreement')
    return dict(real=True,verified_receipts=len(table),replicas=replicas,android=proof,
                formal_case_passed=False)


if __name__=='__main__':
    print(json.dumps(verify.check(Path(sys.argv[1]),Path(sys.argv[2]),check_backup),indent=2))
