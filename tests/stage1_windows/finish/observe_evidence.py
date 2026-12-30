"""Verify negative inputs independently of bootstrap and count only signed deliveries."""
from review import ev, verify_transport, must, ROOTS, ALL, Path, sys, Counter
from guard_round import BAD, BAD_PACKAGES, WORDS, PAIR, OTHER


def evidence(folder,lib,scenario):
    def read(name):return ev.read(folder/(name+'.json'))
    c=read('candidate')
    f=c['frozen']
    retired=read('retired')
    real=bool(c['vm'])
    must(c['scenario']==scenario and not c['probe'] and real==retired['vm']==read('devices')['real'],'run')
    must(ev.sha(lib)==f['files']['envelope_ffi.dll'],'library')
    if real:
        must(set(retired['phones'])=={'U-A','V-A'} and read('vm-hashes')==f['files'] and
             f==ev.read(folder.parent/'freeze.json') and
             c['generated']=={**ev.read(folder.parent.parent/'preflight2/candidate.json')['generated'],
                              'Sync.cs':ev.read(folder.parent/'observer.json')['Sync.cs']},'freeze')
    trace=[ev.loads(l) for l in (folder/'trace.jsonl').read_text('utf8').splitlines()]
    if real:must(any(e['role']=='preflight' and e['data'].get('vm_tcp') for e in trace),'vm')
    must(all('error' not in e['data'] and e['data'].get('exit',0)==0 for e in trace),'workers')
    calls=[]
    pending=None
    for e in trace:
        data=e['data']
        if e['role']=='command':
            must(not pending,'in flight')
            pending=data
        if 'reply' in data:
            r=data['reply']
            must(pending and pending['actor']==e['role'] and ('denied' in r)==pending['negative'],'response')
            calls.append((e['case'],e['role'],pending,r))
            pending=None
    must(not pending,'terminal')
    return read,real,retired,trace,calls
