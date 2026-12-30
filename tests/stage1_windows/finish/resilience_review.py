"""Prove automatic store retry, both replicas and continued two-way traffic."""
from guarded_review import evidence, transport, report, must, Counter, ev, ALL


def verify(folder,lib):
    read,real,retired,trace,calls=evidence(folder,lib,'resilience')
    mode=folder.name.split('_')[0]
    expected={'after':503,'busy':503,'limited':429,'disconnect':'closed'}[mode]
    after={d:r for phase,d,q,r in calls if phase=='reopen' and q['op']=='rows'}
    must(set(after)==ALL,'reopen')
    replicas,audit,sent=transport(folder,lib,read,trace,after)
    events=lambda role:[x['data'] for x in trace if x['role']==role and x['case']=='continuous']
    must(Counter(x['actor'] for x in events('start'))==Counter(ALL),'one process per participant')
    exchanges=events('exchange')
    must(len(exchanges)==8 and len(sent)==24 and len(events('recovery'))==8,'total')
    bodies={e['texts'][0]:e['actor'] for e in exchanges}
    must(len(bodies)==8,'unique messages')
    commands=[(d,q['op'],r) for phase,d,q,r in calls if phase=='continuous']
    must(len(commands)==40,'no manual work')
    waits={}
    for i,x in enumerate(exchanges):
        d=x['actor']
        group=commands[5*i:5*i+5]
        must(group[0][:2]==(d,'text') and group[-1][:2]==(d,'poll') and
             {v[:2] for v in group[1:-1]}=={(t,'pull') for t in ALL-{d}},'no manual resend')
        must(set(x['targets'])==ALL-{d} and all(group[-1][2]['sent'][k][2]=='delivered' for k in x['ids']),'delivered')
    for d in ALL:
        row=after[d]
        must(len(row['rows'])==len({m['id'] for m in row['rows']})==8 and
             {m['text'] for m in row['rows']}==set(bodies) and
             all(m['direction']==('outgoing' if bodies[m['text']][0]==d[0] else 'incoming')
                 for m in row['rows']),'payload or direction '+d)
        must(len(row['sent'])==len(row['received'])==6 and
             all(v[2]=='delivered' for v in row['sent'].values()),'terminal state '+d)
        first,second=[v for v in events('recovery') if v['actor']==d]
        must([first['turn'],second['turn']]==[0,1] and first['mode']==second['mode']==mode
             and first['attempts']==second['attempts'],'returned to normal')
        attempts=first['attempts']
        a,z=attempts[0],attempts[-1]
        ids=[x['ids'] for x in exchanges if x['actor']==d]
        must(len(attempts)==2 and a['status']==expected and z['status']==z['upstream']==200
             and a.get('upstream')==(200 if mode in ('after','disconnect') else None)
             and a['id'] in ids[0] and a['id'] not in ids[1]
             and all(a[k]==z[k] for k in ('id','digest','operation')) and
             a['nonce_hash']!=z['nonce_hash'],'store retry '+d)
        waits[d]=z['ms']-a['delay']
    codes=Counter(e['data']['status'] for e in trace if 'http' in e['data'])
    return dict(real=real,scenario='resilience',mode=mode,signed=len(sent),replicas=replicas,
        head=audit['head'],wait_ms=waits,statuses=dict(codes),trace=ev.sha(folder/'trace.jsonl'),
        end=retired['at'],formal_case_passed=False)


if __name__=='__main__':report(verify)
