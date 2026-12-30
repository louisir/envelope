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
             c['generated']==ev.read(folder.parent/'preflight2/candidate.json')['generated'],'freeze')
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


def transport(folder,lib,read,trace,after,roots=ROOTS):
    targets={}
    exchanges=[]
    for e in trace:
        if e['role']!='exchange':continue
        x=e['data']
        actor=x['actor']
        keys=Counter(after[t]['key'] for t in x['targets'])
        must(after[actor]['key']==x['source'] and keys==Counter(x['keys']) and
             len(x['ids'])==len(keys) and not targets.keys()&set(x['ids']),'audience')
        targets.update(dict.fromkeys(x['ids'],x['source']))
        exchanges.append((x['ids'],keys))
    replicas,audit,sent=verify_transport(folder,lib,read,list(after.values()),targets,exchanges,after,set(),roots=roots)
    for d,r in after.items():
        must(set(r['received'])=={i for i,k in sent.items() if k==r['key']},'client receipts '+d)
    return replicas,audit,sent


def verify(folder,lib):
    read,real,retired,trace,calls=evidence(folder,lib,'guarded')
    def select(phase,d,op):
        return [(q,r) for p,t,q,r in calls if phase==p and t==d and q['op']==op]
    after={d:select('reopen',d,'rows')[0][1] for d in ALL}
    devices=set()
    for d in ROOTS:
        mate=PAIR[d]
        original=select('enroll',d,'root')[0][1]['roster']
        for variant in (*BAD,'valid'):
            phase='valid' if variant=='valid' else 'request-'+variant
            req=select(phase,mate,'request')[0][1]['request']
            must(req['device_id'] not in devices,'reused request')
            devices.add(req['device_id'])
            (q,r),=select(phase,d,'approve')
            if variant=='valid':
                must(r['approval']['pairing_request']==req and r['roster']==after[d]['roster'],'issued')
            else:
                must(r['roster']==original and 'denied' in r and 'approval' not in r and
                     (q.get('raw') is not None or q['request']!=req or q['challenge']!=req['challenge']),'invalid request')
                must(not any(e['case']==phase and e['data'].get('http')=='/v2/accounts/devices'
                             for e in trace),'published despite refusal')
        complete=select('valid',mate,'complete')
        must([q.get('variant') for q,r in complete]==[*BAD_PACKAGES,None,'duplicate'],'packages')
        for q,r in complete[:4]:
            must('denied' in r and r['pending'] and not r.get('bound') and not r['contacts']
                 and not r['received'] and not r['sent'] and not r['messages'],'partial binding')
        must(complete[4][0]['approval']==complete[5][0]['approval'] and
             'denied' in complete[5][1] and complete[4][1]['roster']==complete[5][1]['roster']==after[d]['roster']
             ==after[mate]['roster'] and after[d]['version']==2,'replay completion')
    for d in ALL:
        initial=select('invalid',d,'state')[0][1]
        words=select('invalid',d,'invalidWords')
        previews=select('invalid',d,'preview')
        must([q['sample'] for q,r in words]==list(WORDS) and len(previews)==3,'inputs')
        for q,r in words+previews:
            must(all(r[k]==initial[k] for k in ('contacts','messages','received','sent','account','key','device','version')),'mutation')
        must(all('denied' in r for q,r in words+previews[:2]) and
             previews[-1][1]['preview']==after[OTHER[d]]['account'],'refusals')
        must(len(after[d]['rows'])==len({row['id'] for row in after[d]['rows']})==6,'history')
    replicas,audit,sent=transport(folder,lib,read,trace,after)
    codes=Counter(e['data']['status'] for e in trace if 'http' in e['data'])
    must(len(sent)==18 and max(codes)<500,'messages')
    return dict(real=real,scenario='guarded',signed=len(sent),replicas=replicas,head=audit['head'],
        requests=14,packages=10,invalid_words=12,invalid_contacts=8,
        statuses=dict(codes),trace=ev.sha(folder/'trace.jsonl'),end=retired['at'],formal_case_passed=False)


def report(fn):
    folder,lib=map(Path,sys.argv[1:])
    r=fn(folder,lib)
    ev.write_new(folder/'verified.json',r)
    print(r['scenario'],r['real'],r['signed'],r['statuses'])


if __name__=='__main__':report(verify)
