"""Check all signatures and cross-platform received bytes for a single large input."""
from review import ev, verify_transport, must, ROOTS, ALL, Path, sys, Counter
from hashlib import sha256


def verify(folder,library):
    def read(name):return ev.read(folder/(name+'.json'))
    from matrix import plan
    who_sent,cut,delta=plan(folder)
    c=read('candidate')
    f=c['frozen']
    real=bool(c['vm'])
    retired=read('retired')
    must(not c['probe'] and c['scenario']==folder.name.split('_',1)[0] and real==retired['vm']==read('devices')['real'],'run')
    must(f['files']['envelope_ffi.dll']==ev.sha(library),'native')
    if real:
        must(set(retired['phones'])=={'U-A','V-A'} and read('vm-hashes')==f['files']
             and f==ev.read(folder.parent/'freeze.json'),'freeze')
    trace=[ev.loads(line) for line in (folder/'trace.jsonl').read_text('utf8').splitlines()]
    must(not any('error' in e['data'] or e['data'].get('exit',0)!=0 for e in trace),'workers')
    if real:
        must(any(e['role']=='preflight' and e['data'].get('vm_tcp') for e in trace),'VM')
    http=[e['data'] for e in trace if 'http' in e['data']]
    require_roster=False
    calls=[(e['role'],e['case'],e['data']['http'],e['data']['status']) for e in trace if 'http' in e['data']]
    for i,(who,phase,path,status) in enumerate(calls):
        if status==200:
            continue
        if status==403 and (who,phase,path)==('U-A','enroll','/v2/accounts/devices/lookup'):
            must(not require_roster and calls[i+1]==(who,phase,'/v2/accounts/devices',200) and
                 (who,phase,path,200) in calls[i+1:],'enrollment')
            require_roster=True
        else:
            must(status==409 and path=='/v2/devices/register' and
                 (who,phase,path,200) in calls[i+1:],'unexpected status')
    stops=[e for e in trace if e['data'].get('aborted')]
    partial=0
    if cut is None:
        must(not stops,'unexpected interruption')
    else:
        must(len(stops)==1 and stops[0]['case']=='partial' and stops[0]['role']==cut and
             stops[0]['data']['stopped'],'partial stop')
        def replies(case):
            return [e['data']['reply'] for e in trace if e['role']==cut and
                    e['case']==case and 'reply' in e['data']]
        pages=[e['data'] for e in trace if e['case']=='partial' and e['role']==cut and 'http' in e['data']]
        must(len([e for e in pages if e['http'].endswith('/pull') and e['status']==200])==2
             and not any(e['http'].endswith('/results') for e in pages),'interruption point')
        saved,resumed,*rest=replies('receive-'+cut)
        partial=len(saved['received'])
        stats=resumed['sync']
        must(0<partial<128 and not saved['messages'] and
             set(saved['received'])<set(resumed['received']) and
             stats['Imported']==128-partial and stats['Quarantined']==0 and
             0<=stats['Duplicates']<=partial and stats['Pulled']==stats['Imported']+stats['Duplicates']
             and len(resumed['messages'])==1 and len(set(resumed['received']))==128,'partial state')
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
    must(real and sender==who_sent and size==64*1024**2+delta,'source')
    chunk=bytes((73*i+ord(seed[i%32]))&255 for i in range(256))
    want=sha256((chunk*(size//256+1))[:size]).hexdigest()
    for d,r in after.items():
        must(set(r['received'])=={i for i,k in sent.items() if k==r['key']},'inbox')
        m,=r['rows']
        must(m['hash']==want and m['size']==size and
             m['direction']==('incoming' if d[0]!=sender[0] else 'outgoing'),'file')
    return dict(real=real,scenario=c['scenario'],signed=len(sent),replicas=replicas,head=audit['head'],
                size=size,sender=sender,sha256=want,verified_copies=4,partial=partial,
                statuses=dict(Counter(e['data']['status'] for e in trace if 'http' in e['data'])),
                end=retired['at'],trace=ev.sha(folder/'trace.jsonl'),formal_case_passed=False)


if __name__=='__main__':
    folder,lib=map(Path,sys.argv[1:])
    result=verify(folder,lib)
    ev.write_new(folder/'verified.json',result)
    print(result['real'],result['sender'],result['size'],result['signed'],result['statuses'])

