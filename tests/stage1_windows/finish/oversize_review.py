"""Reject any over-limit outbox, successful submission or persisted logical file."""
from review import ev, verify_transport, must, ALL, Path, sys, Counter
from hashlib import sha256


def verify(folder,library):
    def read(n):return ev.read(folder/(n+'.json'))
    c=read('candidate')
    f=c['frozen']
    retired=read('retired')
    must(c['vm'] and c['scenario']=='oversize' and not c['probe'] and retired['vm'] and
         read('devices')['real'] and set(retired['phones'])=={'U-A','V-A'},'real devices')
    must(f==ev.read(folder.parent/'freeze.json') and f['files']==read('vm-hashes') and
         f['files']['envelope_ffi.dll']==ev.sha(library),'frozen')
    a=[ev.loads(l) for l in (folder/'trace.jsonl').read_text('utf8').splitlines()]
    must(any(e['role']=='preflight' and e['data'].get('vm_tcp') for e in a),'vm network')
    errors={'V-A':'SecureStoreException','U-W':'InvalidDataException'}
    for d,kind in errors.items():
        part=[e for e in a if e['case']=='refuse-'+d]
        cmd,=[e['data'] for e in part if e['role']=='command' and e['data']['op']=='file']
        must(cmd['actor']==d and cmd['size']==67108865,'input')
        err,=[e['data'] for e in part if e['role']==d and 'error' in e['data']]
        must(err['error']==kind,'exception')
        expected='ReadDeviceFileAsync' if d=='U-W' else '_DeviceFiles._deviceRead'
        must(any(expected in frame for frame in err['stack']),'size check')
        must(not any(e['data'].get('http','').endswith(('/envelopes','/results')) for e in part),'submission')
        must(any(e['role']==d and 'exit' in e['data'] for e in part),'exit')
    for e in a:
        case=e['case']
        d=e['data']
        if 'error' in d or d.get('exit',0)!=0:
            must(e['role'] in errors and case=='refuse-'+e['role'],'unplanned worker failure')
    def rows(phase):
        snapshots=[e for e in a if e['case']==phase and 'rows' in e['data'].get('reply',{})
                   and e['data']['reply']['seq']==0]
        must(len(snapshots)==4,'one initial snapshot per device')
        if phase=='after-refusal':
            first_send=min(e['mono'] for e in a if e['case']==phase and e['role']=='source')
            must(all(e['mono']<first_send for e in snapshots),'before valid controls')
        return {e['role']:e['data']['reply'] for e in snapshots}
    before,after=rows('after-refusal'),rows('reopen')
    must(set(before)==set(after)==ALL,'reopen')
    for r in before.values():
        must(not (r['rows'] or r['messages'] or r['sent'] or r['received']),'mutation')
    sources=[e['data'] for e in a if e['role']=='source']
    wanted={s['actor']:sha256(bytes([ord(s['seed'][0])])).hexdigest() for s in sources}
    must(len(sources)==2 and wanted.keys()==errors.keys() and all(x['size']==1 for x in sources),'controls')
    exchanges=[]
    targets={}
    for x in (e['data'] for e in a if e['role']=='exchange'):
        must(x['source']==after[x['actor']]['key'] and len(x['ids'])==3,'fanout')
        targets.update(dict.fromkeys(x['ids'],x['source']))
        exchanges.append((x['ids'],Counter(after[t]['key'] for t in ALL-{x['actor']})))
    must(len(exchanges)==2 and len(targets)==6,'extra submission')
    replicas,audit,sent=verify_transport(folder,library,read,list(after.values()),targets,exchanges,after,set())
    for d,r in after.items():
        must(set(r['received'])=={i for i,k in sent.items() if k==r['key']},'receipt target')
        must(Counter((m['size'],m['hash'],m['direction']) for m in r['rows'])==
             Counter((1,h,'outgoing' if t[0]==d[0] else 'incoming') for t,h in wanted.items()),'content')
    http=[e['data'] for e in a if 'http' in e['data']]
    must(all(h['status']<500 for h in http),'5xx')
    for suffix in ('/envelopes','/results'):
        must([h['status'] for h in http if h['http'].endswith(suffix)]==[200]*6,'unexpected file request')
    return dict(scenario='oversize',real=True,refused=errors,size=67108865,signed=len(sent),
                replicas=replicas,head=audit['head'],statuses=dict(Counter(h['status'] for h in http)),
                verified_copies=8,end=retired['at'],trace=ev.sha(folder/'trace.jsonl'),formal_case_passed=False)


if __name__=='__main__':
    folder,lib=map(Path,sys.argv[1:])
    result=verify(folder,lib)
    ev.write_new(folder/'verified.json',result)
    print(result['scenario'],result['real'],result['signed'],result['statuses'])
