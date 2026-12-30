"""A fresh real-device repeat with a verified exit for every VM worker."""
from pathlib import Path
import sys
from capacity_review import verify
from capacity_pages import audit
from guarded_review import ev, must


def inspect_run(folder,lib):
    meta=ev.read(folder.with_suffix('.streams.json'))
    must(meta=={name:ev.sha(Path(__file__).with_name(name)) for name in
               ('capacity_clean.py','capacity_clean_review.py')},'wrapper')
    r=verify(folder,lib)
    trace=[ev.loads(x) for x in (folder/'trace.jsonl').read_bytes().splitlines()]
    repeats=audit(trace)
    starts=[e['case'] for e in trace if e['role']=='start' and e['data']['actor']=='V-W']
    exits=[e['case'] for e in trace if e['role']=='V-W' and e['data'].get('exit')==0]
    clean=[e['case'] for e in trace if e['role']=='V-W' and e['data'].get('vm_streams_closed')]
    must(r['real'] and ['setup',*starts]==exits==clean and len(clean)>=5,'VM cleanup')
    log=folder.with_suffix('.log').read_text('utf8',errors='replace')
    must('Traceback' not in log and 'Exception ignored' not in log,'shutdown log')
    return dict(r,vm_clean=clean,redeliveries=repeats,wrapper=meta)


if __name__=='__main__':
    folder,lib=map(Path,sys.argv[1:])
    r=inspect_run(folder,lib)
    ev.write_new(folder/'verified.json',r)
    print('VM clean',r['signed'],len(r['vm_clean']),r['redeliveries'])

