"""Verify archived content, active/revoked device sets and interrupted restore controls."""
from review import ev, verify_transport, must, ROOTS, ALL, Path, sys, Counter
from verify import LINKS, MATE


def check(folder, library):
    def read(name): return ev.read(folder/(name+'.json'))
    c=read('candidate')
    f=c['frozen']
    real=bool(c['vm'])
    retired=read('retired')
    must(c['scenario']=='backups' and not c['probe'] and real==retired['vm']==read('devices')['real'],'retired')
    must(f['files']['envelope_ffi.dll']==ev.sha(library),'native')
    if real:
        must(set(retired['phones'])=={'U-A','V-A'} and read('vm-hashes')==f['files']
             and f==ev.read(folder.parent/'freeze.json'),'freeze')
    trace=[ev.loads(line) for line in (folder/'trace.jsonl').read_text('utf8').splitlines()]
    def replies(role,case):
        return [e['data']['reply'] for e in trace if e['role']==role and e['case']==case and 'reply' in e['data']]
    must(not any('error' in e['data'] or e['data'].get('exit',0)!=0 for e in trace),'worker failure')
    if real: must(any(e['role']=='preflight' and e['data'].get('vm_tcp') for e in trace),'vm')
    after={d:replies(d,'reopen')[-1] for d in ROOTS}
    old={d:replies(d,'valid')[-1] for d in LINKS}
    all_states=after|old
    targets={}
    exchanges=[]
    for e in trace:
        if e['role']!='exchange':
            continue
        x=e['data']
        expected=[all_states[d]['key'] for d in (ALL if e['case']=='baseline' else ROOTS) if d!=x['actor']]
        must(sorted(expected)==sorted(x['keys']) and x['source']==all_states[x['actor']]['key'],'targets')
        targets.update(dict.fromkeys(x['ids'],x['source']))
        exchanges.append((x['ids'],Counter(expected)))
    replicas,audit,sent=verify_transport(folder,library,read,list(all_states.values()),targets,exchanges,
                                        after,{r['key'] for r in old.values()})
    must(len(sent)==14,'bound messages')
    for d,r in all_states.items():
        must(len(r['rows'])==len({m['id'] for m in r['rows']})==(6 if d in ROOTS else 4),'history')
        must(set(r['received'])=={i for i,k in sent.items() if k==r['key']},'outbox')
    for d in ROOTS:
        t=MATE[d]
        archive,=[r for r in replies(t,'baseline') if r.get('auto')]
        must(archive['retained']==1 and archive['first'].lower()!=archive['wire_hash'].lower(),'auto')
        before=[r for r in replies(d,'valid') if 'outcome' in r]
        rejected,=[r for r in replies(d,'revoked') if 'outcome' in r]
        must([r['outcome'] for r in before]==['rejected','ok'] and rejected['outcome']=='rejected','restore')
        hashes=[e['data']['wire_hash'] for e in trace if e['role']=='command' and
                e['data']['actor']==d and e['data']['op']=='restore']
        must(len(hashes)==3 and hashes[0]!=hashes[1]==hashes[2]==archive['wire_hash'],'identical archive')
        must(replies(t,'old')[-1]['denied']=='AUTH_FAILED' and after[d]['version']==3,'old device')
    return dict(real=real,scenario='backups',signed=len(sent),replicas=replicas,head=audit['head'],
                archive_writes=4,accepted=2,rejected_tamper=2,rejected_revoked=2,old_denied=2,
                statuses=dict(Counter(e['data']['status'] for e in trace if 'http' in e['data'])),
                end=retired['at'],trace=ev.sha(folder/'trace.jsonl'),formal_case_passed=False)


if __name__=='__main__':
    folder,lib=map(Path,sys.argv[1:])
    result=check(folder,lib)
    ev.write_new(folder/'verified.json',result)
    print(result['real'],result['signed'],result['statuses'])

