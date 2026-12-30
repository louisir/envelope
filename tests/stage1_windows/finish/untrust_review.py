from guarded_review import transport, report, must, Counter, ev, ALL, ROOTS


def verify(folder,lib):
    def read(name):return ev.read(folder/(name+'.json'))
    c,retired=read('candidate'),read('retired')
    real=bool(c['vm'])
    f=c['frozen']
    must(c['scenario']=='untrust' and not c['probe'] and real==retired['vm']==read('devices')['real'],'metadata')
    must(ev.sha(lib)==f['files']['envelope_ffi.dll'],'library')
    if real:
        must(set(retired['phones'])=={'U-A','V-A'} and read('vm-hashes')==f['files'] and
             f==ev.read(folder.parent/'freeze.json') and
             c['generated']==ev.read(folder.parent/'preflight2/candidate.json')['generated'],'freeze')
    trace=[ev.loads(l) for l in (folder/'trace.jsonl').read_text('utf8').splitlines()]
    if real:must(any(e['role']=='preflight' and e['data'].get('vm_tcp') for e in trace),'vm')
    def events(p):
        return [e for e in trace if e['case']==p]
    refusals={}
    for d in ROOTS:
        phase=events('untrusted-'+d)
        cert,=[e['data'] for e in phase if e['role']=='certificate']
        refusal,=[e['data'] for e in phase if e['role']=='tls_refusal']
        code,=[e['data']['error'] for e in phase if e['role']==d and 'error' in e['data']]
        must(cert['expected']!=cert['actual'] and cert['actor']==refusal['actor']==d and
             code==refusal['kind'] and refusal['closed'] and 'application-data' not in refusal['closed'] and
             not any('http' in e['data'] for e in phase),'certificate changed')
        if not (real and d.endswith('-A')):
            must(all('CERTIFICATE' in why for why in refusal['closed']),'TLS alert')
        must(code in ('IOException','HttpRequestException','HandshakeException','EnvelopeHaServerException',
                      'RelayHaException','AuthenticationException','SocketException'),'TLS client exception '+str(code))
        refusals[d]=code
    for e in trace:
        if 'error' in e['data'] or e['data'].get('exit',0):
            must(e['role'] in ROOTS and e['case']=='untrusted-'+e['role'],'unrelated failure')
    def replies(p,d):return [e['data']['reply'] for e in events(p) if e['role']==d and 'reply' in e['data']]
    after={d:replies('reopen',d)[0] for d in ALL}
    for d in ALL:
        start=replies('baseline',d)[-1]
        restored=replies('healthy',d)[0]
        must(all(start[k]==restored[k] for k in ('roster','contacts','sent','received','rows')) and
             len(after[d]['rows'])==6,'unchanged')
    replicas,audit,sent=transport(folder,lib,read,trace,after)
    codes=Counter(e['data']['status'] for e in trace if 'http' in e['data'])
    must(len(sent)==18 and max(codes)<500,'traffic')
    return dict(real=real,scenario='untrust',signed=len(sent),replicas=replicas,head=audit['head'],
        refusals=refusals,statuses=dict(codes),trace=ev.sha(folder/'trace.jsonl'),
        end=retired['at'],formal_case_passed=False)


if __name__=='__main__':report(verify)
