"""Verify both migrations by independently matching source IDs, recipients and replica signatures."""
from review import ev, verify_transport, must, ROOTS, ALL, Path, sys, Counter
from hashlib import sha256


def inventory(r):
    return sorted((m['conversation'],m['id'],m['peer'],m['direction'],m['text'],m.get('hash'),
                   m.get('size'),m['read']) for m in r['rows'])


def metadata(r):
    return {gid:{k:v for k,v in group.items() if k!='trusted'} for gid,group in r['groups'].items()}


def verify(folder,lib):
    def read(name):return ev.read(folder/(name+'.json'))
    c=read('candidate')
    f=c['frozen']
    real=bool(c['vm'])
    retired=read('retired')
    must(not c['probe'] and c['scenario']=='same_restore' and real==retired['vm']==read('devices')['real'],'run')
    must(ev.sha(lib)==f['files']['envelope_ffi.dll'],'library')
    if real:must(set(retired['phones'])=={'U-A','V-A'} and read('vm-hashes')==f['files'] and
                 f==ev.read(folder.parent/'freeze.json'),'freeze')
    trace=[ev.loads(l) for l in (folder/'trace.jsonl').read_text('utf8').splitlines()]
    if real:must(any(e['role']=='preflight' and e['data'].get('vm_tcp') for e in trace),'vm')
    must(all('error' not in e['data'] and e['data'].get('exit',0)==0 and e['data'].get('status',200)<500
             for e in trace if 'status' not in e['data'] or 'http' in e['data']),'failure')
    def replies(phase,d):
        return [e['data']['reply'] for e in trace if e['case']==phase and e['role']==d and 'reply' in e['data']]
    slots=ALL|{'C-W'}
    sources={d:replies('archive',d)[-1] for d in slots}
    cold={d:replies('restored',d)[0] for d in slots}
    after={d:replies('reopen',d)[-1] for d in slots}
    for d in slots:
        a,b,z=sources[d],cold[d],after[d]
        must(a['account']==b['account']==z['account'] and b['key']==z['key'] and
             (a['key']!=z['key'])==(d in ROOTS),'keys')
        must(inventory(a)==inventory(b) and metadata(a)==metadata(b)==metadata(z) and
             a['proofs']==b['proofs'] and a['contacts']==b['contacts']==z['contacts'],'state')
        must(set(inventory(a))<=set(inventory(z)) and len(z['rows'])==len({m['id'] for m in z['rows']})
             ==(18 if d=='C-W' else 24),'no duplicate')
        if d not in ROOTS:continue
        starts={e['case']:e['data'] for e in trace if e['role']=='start' and e['data']['actor']==d}
        must(starts['archive']['store']==starts['old']['store']!=starts['replace']['store']==
             starts['resume']['store']==starts['reopen']['store'] and not starts['resume']['fresh'],'restart')
        must([r['version'] for r in replies('replace',d)+replies('retire',d)]==[3,4] and
             z['roster']['revoked_device_ids']==[a['device']] and
             all(x['device_id']!=a['device'] for x in z['roster']['devices']),'old credential')
        old,=replies('old',d)
        must(old['denied']=='AUTH_FAILED' and old['key']==a['key'] and
             old['messages']==a['messages'] and old['received']==a['received'],'old route')
        rr=replies('resume',d)
        wires=[e['data']['wire_hash'] for e in trace if e['role']=='command' and e['case']=='resume'
               and e['data']['actor']==d and e['data']['op']=='restore']
        must(len(rr)==6 and all(not r['rows'] and not r['groups'] for r in rr[:4]) and
             [r['outcome'] for r in rr[1:]]==['rejected']*3+['ok']*2,'restore')
        must(wires[0] in {sources[t]['wire_hash'] for t in ROOTS if t!=d}
             and wires[1]==wires[3]==wires[4]==a['wire_hash']!=wires[2] and
             all(inventory(r)==inventory(a) and metadata(r)==metadata(a) for r in rr[4:]),'archive')
    groups=sources['U-A']['groups']
    must(Counter((g['policy'],g['owner']) for g in groups.values())==
         Counter((p,sources[d]['account']) for d in ROOTS for p in ('normal','verified','consensus')),'policies')
    for gid,g in groups.items():
        must([m['kind'] for m in g['log']]==['create','accept','accept','rename'] and g['active'] and
             g['epoch']==4 and all(metadata(z)[gid]==metadata(sources['U-A'])[gid] for z in after.values()),'events')
    targets={}
    exchanges=[]
    for e in trace:
        if e['role']!='exchange':continue
        x=e['data']
        actors=after if e['case']=='restored' else sources
        d=x['actor']
        expect=(slots if x['action']=='group' else ALL)-{d}
        keys=Counter(actors[t]['key'] for t in expect)
        must(set(x['targets'])==expect and keys==Counter(x['keys']) and x['source']==actors[d]['key']
             and len(x['ids'])==len(expect) and not set(x['ids'])&targets.keys(),'audience')
        targets.update(dict.fromkeys(x['ids'],x['source']))
        exchanges.append((x['ids'],keys))
    states=list(after.values())+[sources[d] for d in ROOTS]
    replicas,audit,sent=verify_transport(folder,lib,read,states,targets,exchanges,after,
        {sources[d]['key'] for d in ROOTS},roots=(*ROOTS,'C-W'))
    must(len(sent)==186 and all(set(r['received'])=={i for i,k in sent.items() if k==r['key']}
                               for r in states),'receipts')
    for x in [e['data'] for e in trace if e['role']=='group_turn' and e['data']['kind']=='file']:
        marker=x['marker']
        digest=sha256(bytes((73*i+ord(marker[i%32]))&255 for i in range(8192))).hexdigest()
        for r in after.values():
            must(sum(m['conversation']==x['gid'] and m.get('hash')==digest and m.get('size')==8192
                     for m in r['rows'])==1,'attachment')
    return dict(scenario=c['scenario'],real=real,signed=len(sent),replicas=replicas,head=audit['head'],
                statuses=dict(Counter(e['data']['status'] for e in trace if 'http' in e['data'])),
                same_platform=2,revoked=2,groups=6,restores=4,refused=6,trace=ev.sha(folder/'trace.jsonl'),
                end=retired['at'],formal_case_passed=False)


if __name__=='__main__':
    path,lib=map(Path,sys.argv[1:])
    r=verify(path,lib)
    ev.write_new(path/'verified.json',r)
    print(r['real'],r['signed'],r['statuses'])
