"""Check all signatures and cross-platform received bytes for a single large input."""
from review import ev, verify_transport, must, ROOTS, ALL, Path, sys, Counter
from hashlib import sha256


def verify(folder,library):
    def read(name):return ev.read(folder/(name+'.json'))
    c=read('candidate')
    f=c['frozen']
    real=bool(c['vm'])
    retired=read('retired')
    must(not c['probe'] and c['scenario']=='maximum' and real==retired['vm']==read('devices')['real'],'run')
    must(f['files']['envelope_ffi.dll']==ev.sha(library),'native')
    if real:
        must(set(retired['phones'])=={'U-A','V-A'} and read('vm-hashes')==f['files']
             and f==ev.read(folder.parent/'freeze.json'),'freeze')
    trace=[ev.loads(line) for line in (folder/'trace.jsonl').read_text('utf8').splitlines()]
    must(not any('error' in e['data'] or e['data'].get('exit',0)!=0 for e in trace),'workers')
    if real:
        must(any(e['role']=='preflight' and e['data'].get('vm_tcp') for e in trace),'VM')
    http=[e['data'] for e in trace if 'http' in e['data']]
    # Inspect the actual enrollment sequence, not a blanket 403/409 exemption.
    observed=[(e['role'],e['case'],e['data']['http'],e['data']['status'])
              for e in trace if 'http' in e['data']]
    failures=[x for x in observed if x[-1]!=200]
    must(real and failures==[
        ('U-A','enroll','/v2/accounts/devices/lookup',403),
        ('V-W','receive-V-W','/v2/devices/register',409)],'unexpected transport response')
    i=observed.index(failures[0])
    must(observed[i+1]==('U-A','enroll','/v2/accounts/devices',200) and
         ('U-A','enroll','/v2/accounts/devices/lookup',200) in observed[i+2:],'no published roster')
    j=observed.index(failures[1])
    must(observed[j+2]==('V-W','receive-V-W','/v2/devices/register',200) and
         observed[j+3][:2]==('V-W','receive-V-W') and observed[j+3][2].endswith('/pull') and
         observed[j+3][3]==200,'registration did not recover')
    for endpoint in ('/envelopes','/results'):
        must(sum(e['http'].endswith(endpoint) and e['status']==200 for e in http)==384,'http count')
    after={e['role']:e['data']['reply'] for e in trace if e['case']=='reopen' and 'reply' in e['data']}
    source,=[e['data'] for e in trace if e['role']=='source']
    x,=[e['data'] for e in trace if e['role']=='exchange']
    sender=source['actor']
    must(set(after)==ALL and x['actor']==sender and len(x['ids'])==384,'fanout')
    expected=[after[t]['key'] for t in ALL-{sender}]
    targets=dict.fromkeys(x['ids'],after[sender]['key'])
    exchanges=[(x['ids'],Counter(expected*128))]
    replicas,audit,sent=verify_transport(folder,library,read,list(after.values()),targets,exchanges,after,set())
    seed=source['seed']
    size=source['size']
    must(size==64*1024**2 and sender=='U-W','maximum size direction')
    chunk=bytes((73*i+ord(seed[i%32]))&255 for i in range(256))
    want=sha256((chunk*(size//256+1))[:size]).hexdigest()
    for d,r in after.items():
        must(set(r['received'])=={i for i,k in sent.items() if k==r['key']},'inbox')
        m,=r['rows']
        must(m['hash']==want and m['size']==size and
             m['direction']==('incoming' if d[0]!=sender[0] else 'outgoing'),'file')
    return dict(real=real,scenario='maximum',signed=len(sent),replicas=replicas,head=audit['head'],
                size=size,sender=sender,sha256=want,verified_copies=4,
                reviewer=ev.sha(Path(__file__)),exceptions=failures,
                statuses=dict(Counter(e['data']['status'] for e in trace if 'http' in e['data'])),
                end=retired['at'],trace=ev.sha(folder/'trace.jsonl'),formal_case_passed=False)


if __name__=='__main__':
    folder,lib=map(Path,sys.argv[1:])
    result=verify(folder,lib)
    ev.write_new(folder/'verified.json',result)
    print(result['real'],result['sender'],result['size'],result['signed'],result['statuses'])

