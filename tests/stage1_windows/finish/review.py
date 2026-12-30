"""Check independent device records, control proofs and both replica databases."""
from collections import Counter
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'sync/check'))
from verify import ev, verify_transport, must, ROOTS, ALL


def verify(folder,library):
    def read(name): return ev.read(folder/(name+'.json'))
    c=read('candidate')
    f=c['frozen']
    real=bool(c['vm'])
    retired=read('retired')
    must(not c['probe'] and real==retired['vm']==read('devices')['real'],'retired')
    must(f['files']['envelope_ffi.dll']==ev.sha(library),'native')
    if real:
        must(set(retired['phones'])=={'U-A','V-A'} and read('vm-hashes')==f['files']
             and f==ev.read(folder.parent/'freeze.json'),'freeze')
    trace=[ev.loads(line) for line in (folder/'trace.jsonl').read_text('utf8').splitlines()]
    def events(role,case=None):
        return [e['data'] for e in trace if e['role']==role and (case is None or e['case']==case)]
    if real: must(any(e.get('vm_tcp') for e in events('preflight')),'VM')
    must(not any('error' in e['data'] or e['data'].get('exit',0)!=0 for e in trace),'worker failure')
    after={e['role']:e['data']['reply'] for e in trace if e['case']=='reopen' and 'reply' in e['data']}
    must(ALL<=set(after),'devices')
    xfers=events('exchange')
    targets={}
    exchanges=[]
    for x in xfers:
        ids=x['ids']
        keys=[after[t]['key'] for t in x['targets']]
        must(x['source']==after[x['actor']]['key'] and sorted(keys)==sorted(x['keys'])
             and not set(ids)&set(targets) and len(set(ids))==len(ids),'binding')
        targets.update(dict.fromkeys(ids,x['source']))
        exchanges.append((ids,Counter(keys*x.get('parts',1))))
    roots=set(ROOTS)|(set(after)-ALL)
    replicas,audit,sent=verify_transport(folder,library,read,list(after.values()),targets,exchanges,
                                        after,set(),roots=roots)
    for state in after.values():
        must(set(state['received'])=={i for i,k in sent.items() if k==state['key']},'recipient outbox')
    boundaries=events('boundary')
    interruptions=events('interrupt')
    must(len(boundaries)==len(interruptions)==sum(bool(e['data'].get('aborted')) for e in trace),'interruptions')
    for req,b in zip(interruptions,boundaries):
        must(b['actor']==req['actor'] and [i['status'] for i in b['posts']]==
             [200]*(req['nth']-1)+[200 if req['commit'] else None],'barrier')
        for post in b['posts']:
            key=(sent if b['suffix']=='/results' else targets)[post['id']]
            must(key==after[b['actor']]['key'],'same envelope')
    extra={}
    if c['scenario']=='messages':
        must(len(boundaries)==8 and len(sent)==12,'matrix')
        extra['deduplicated']=len(events('redelivery'))
        texts={r['request']['texts'][0]:r['actor'] for r in interruptions if r['request']['op']=='text'}
        for d,r in after.items():
            must(len(r['rows'])==len(texts)==len(set(m['id'] for m in r['rows']))==4,'unique')
            must({m['text']:m['direction'] for m in r['rows']}==
                 {t:'outgoing' if sender[0]==d[0] else 'incoming' for t,sender in texts.items()},'directions')
    else:
        from checks import scenario_check
        extra=scenario_check(c['scenario'],after,events,sent,boundaries)
    statuses=Counter(e['data']['status'] for e in trace if 'http' in e['data'])
    return dict(real=real,scenario=c['scenario'],signed=len(sent),replicas=replicas,head=audit['head'],
                interrupted=len(boundaries),rows={k:len(v['rows']) for k,v in after.items()},
                statuses=dict(statuses),end=retired['at'],trace=ev.sha(folder/'trace.jsonl'),
                formal_case_passed=False,**extra)


if __name__=='__main__':
    folder,lib=map(Path,sys.argv[1:])
    result=verify(folder,lib)
    ev.write_new(folder/'verified.json',result)
    print({k:v for k,v in result.items() if k not in ('replicas','trace')})

