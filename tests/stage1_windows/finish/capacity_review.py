"""Independently verify every control, member, file, child and offline recipient."""
from hashlib import sha256
from guarded_review import evidence, report, must, Counter, ev, verify_transport, ROOTS, ALL


def verify(folder,lib):
    read,real,retired,trace,calls=evidence(folder,lib,'capacity')
    n,policy,origin=folder.name.split('_')[:3]
    size={'g10':10,'g20':20}[n]
    owner,absent={'A':('U-A','V-A'),'W':('V-W','U-W')}[origin]
    after={d:r for p,d,q,r in calls if p=='reopen' and q['op']=='rows'}
    extra=set(after)-ALL
    users={r['account'] for r in after.values()}
    must(set(after)==ALL|extra and len(extra)==size-2 and len(users)==size and
         len({r['key'] for r in after.values()})==size+2,'accounts')
    def events(role):return [e['data'] for e in trace if e['role']==role]
    rotation,=events('rotation')
    gid=rotation['gid']
    must(rotation==dict(owner=owner,policy=policy,gid=gid,absent=absent),'rotation')
    controls=events('group_turn')
    must(len(controls)==size and controls[0]['kind']=='create' and controls[0]['actor']==owner and
         {x['actor'] for x in controls[1:] if x['kind']=='accept'}==extra|{absent} and
         all(x['gid']==gid for x in controls),'joins')
    must([q['policy'] for p,d,q,r in calls if q.get('kind')=='create']==[policy],'policy')
    targets={}
    exchanges=[]
    for x in events('exchange'):
        sender=x['actor']
        must(after[sender]['key']==x['source'] and len(x['ids'])==len(set(x['ids']))==size+1 and
             not targets.keys()&set(x['ids']),'exchange')
        targets.update(dict.fromkeys(x['ids'],x['source']))
        exchanges.append((x['ids'],Counter(r['key'] for t,r in after.items() if t!=sender)))
    must(len(targets)==3*size*(size+1),'controls and content')
    replicas,audit,sent=verify_transport(folder,lib,read,list(after.values()),targets,exchanges,after,set(),
                                        roots=set(ROOTS)|extra)
    items=events('item')
    must(len(items)==2*size and all(x['gid']==gid for x in items) and
         Counter((after[x['actor']]['account'],x['kind']) for x in items)==
         Counter((u,k) for u in users for k in ['text','file']),'rotation')
    for x,y in zip(items,events('exchange')[size:],strict=True):
        must(x['ids']==y['ids'] and x['actor']==y['actor'],'content ids')
    held=events('waiting')
    ids=[i for x in held for i in x['ids']]
    must(len(held)==size-1 and len(ids)==len(set(ids))==2*(size-1) and set(ids)=={
         i for x in items for i in x['ids'] if sent[i]==after[absent]['key']},'offline targets')
    must(not any(e['case']=='offline' and (e['role']==absent or e['data'].get('actor')==absent)
                 for e in trace),'offline process')
    for x in held:
        state,=[r for p,d,q,r in calls if p=='offline' and d==x['actor'] and q['op']=='poll']
        must(set(x['ids'])=={i for i,v in state['sent'].items() if v[2]!='delivered'},'premature result')
    r=[r for p,d,q,r in calls if d==absent and p=='catchup']
    must(set(r[1]['received'])-set(r[0]['received'])==set(ids) and not r[0]['rows'],'catch up')
    control=None
    for d,state in after.items():
        group={k:v for k,v in state['groups'][gid].items() if k!='trusted'}
        if control is None:control=group
        must(group==control and group['members']==dict.fromkeys(users,'active') and
             group['owner']==after[owner]['account'] and group['epoch']==len(group['log']),'controls')
        wanted=Counter()
        for x in items:
            seed=x['seed']
            payload=seed if x['kind']=='text' else sha256(bytes(
                 (i*73+ord(seed[i%32]))&255 for i in range(8192))).hexdigest()
            wanted[(payload,0 if x['kind']=='text' else 8192,
                    'outgoing' if after[x['actor']]['account']==state['account'] else 'incoming')]+=1
        got=Counter((m.get('hash') or m['text'],m.get('size') or 0,m['direction'])
                    for m in state['rows'] if m['conversation']==gid)
        must(got==wanted and len(state['rows'])==len({m['id'] for m in state['rows']})==2*size and
             set(state['received'])=={i for i,k in sent.items() if k==state['key']},'device '+d)
    codes=Counter(e['data']['status'] for e in trace if 'http' in e['data'])
    must(max(codes)<500,'server')
    return dict(scenario='capacity',real=real,signed=len(sent),replicas=replicas,head=audit['head'],
                members=size,policy=policy,owner=owner,offline_received=len(ids),files=size*len(after),
                statuses=dict(codes),end=retired['at'],trace=ev.sha(folder/'trace.jsonl'),formal_case_passed=False)


if __name__=='__main__':report(verify)

