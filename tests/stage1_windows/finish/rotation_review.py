"""Audit membership and every message and signature after a cold restart."""
from review import ev, verify_transport, must, ROOTS, ALL, Path, sys, Counter
from hashlib import sha256


def verify(folder,library):
    def read(name):return ev.read(folder/(name+'.json'))
    c=read('candidate')
    f=c['frozen']
    retired=read('retired')
    must(c['vm'] and c['scenario']=='rotation' and not c['probe'] and retired['vm'] and
         read('devices')['real'] and set(retired['phones'])=={'U-A','V-A'},'devices')
    must(f==ev.read(folder.parent/'freeze.json') and f['files']==read('vm-hashes') and
         f['files']['envelope_ffi.dll']==ev.sha(library),'freeze')
    a=[ev.loads(l) for l in (folder/'trace.jsonl').read_text('utf8').splitlines()]
    def events(role):return [e['data'] for e in a if e['role']==role]
    must(any(e.get('vm_tcp') for e in events('preflight')),'vm')
    must(all('error' not in e['data'] and e['data'].get('exit',0)==0 for e in a),'worker')
    after={e['role']:e['data']['reply'] for e in a if e['case']=='reopen' and 'reply' in e['data']}
    must(set(after)==ALL|{'C-W'},'reopen')
    targets={}
    exchanges=[]
    for x in events('exchange'):
        sender=x['actor']
        must(after[sender]['key']==x['source'] and len(x['ids'])==4 and
             not targets.keys()&set(x['ids']),'exchange')
        targets.update(dict.fromkeys(x['ids'],x['source']))
        exchanges.append((x['ids'],Counter(r['key'] for t,r in after.items() if t!=sender)))
    must(len(targets)==216,'controls and content')
    replicas,audit,sent=verify_transport(folder,library,read,list(after.values()),targets,exchanges,after,set(),
                                        roots=set(ROOTS)|{'C-W'})
    groups=events('rotation')
    must(len(groups)==6 and {(g['owner'],g['policy']) for g in groups}==
         {(d,p) for d in ROOTS for p in ['normal','verified','consensus']},'groups')
    users={after[d]['account'] for d in after}
    must(len(users)==3,'member count')
    for g in groups:
        gid=g['gid']
        missing=g['absent']
        items=[x for x in events('item') if x['gid']==gid]
        must(len(items)==6 and Counter((after[x['actor']]['account'],x['kind']) for x in items)==
             Counter((user,k) for user in users for k in ['text','file']),'round robin')
        held=[x for x in events('waiting') if x['gid']==gid]
        ids=[i for x in held for i in x['ids']]
        must(len(held)==2 and len(set(ids))==4 and set(ids)=={
             i for x in items for i in x['ids'] if sent[i]==after[missing]['key']},'four outstanding')
        phase=g['policy']+'-'+g['owner']
        must(not any(e['role']==missing and e['case']=='offline-'+phase for e in a),'offline process')
        r=[e['data']['reply'] for e in a if e['role']==missing and e['case']=='catchup-'+phase and 'reply' in e['data']]
        must(set(r[1]['received'])-set(r[0]['received'])==set(ids),'restored signatures')
        control=None
        for d,state in after.items():
            group={k:v for k,v in state['groups'][gid].items() if k!='trusted'}
            if control is None:control=group
            must(group==control and group['members']==dict.fromkeys(users,'active') and
                 group['owner']==after[g['owner']]['account'] and group['epoch']==len(group['log']),'controls')
            wanted=Counter()
            for x in items:
                seed=x['seed']
                payload=seed if x['kind']=='text' else sha256(bytes(
                     (i*73+ord(seed[i%32]))&255 for i in range(8192))).hexdigest()
                wanted[(payload,0 if x['kind']=='text' else 8192,
                        'outgoing' if after[x['actor']]['account']==state['account'] else 'incoming')]+=1
            got=Counter((m.get('hash') or m['text'],m.get('size') or 0,m['direction'])
                        for m in state['rows'] if m['conversation']==gid)
            must(got==wanted,'file/text/role '+d)
    for r in after.values():
        must(len(r['rows'])==len({m['id'] for m in r['rows']})==36 and
             set(r['received'])=={i for i,k in sent.items() if k==r['key']},'device state')
    codes=Counter(e['data']['status'] for e in a if 'http' in e['data'])
    must(max(codes)<500,'server')
    return dict(scenario='rotation',real=True,signed=len(sent),replicas=replicas,head=audit['head'],
                groups=6,rows=180,offline_received=24,files=90,statuses=dict(codes),
                end=retired['at'],trace=ev.sha(folder/'trace.jsonl'),formal_case_passed=False)


if __name__=='__main__':
    folder,lib=map(Path,sys.argv[1:])
    result=verify(folder,lib)
    ev.write_new(folder/'verified.json',result)
    print(result['scenario'],result['real'],result['signed'],result['statuses'])
