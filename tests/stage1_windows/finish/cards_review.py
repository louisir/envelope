from guarded_review import evidence, transport, report, must, Counter, ev
from cards import LABELS, PAIR, OTHER, FIELDS, malformed


def verify(folder,lib):
    read,real,retired,trace,calls=evidence(folder,lib,'cards')
    def states(p):return {d:r for a,d,q,r in calls if a==p and q['op']=='rows'}
    after=states('reopen')
    must(set(after)==set(LABELS),'clients')
    replicas,audit,sent=transport(folder,lib,read,trace,after)
    for d in LABELS:
        state,=[r for p,t,q,r in calls if p=='previews' and t==d and q['op']=='state']
        samples=[(q,r) for p,t,q,r in calls if p=='previews' and t==d and q['op']=='preview']
        valid,result=samples[-1]
        must(result['preview']==after[OTHER[d]]['account'] and len(samples)==9 and
             [q['sampleText'] for q,r in samples[:-1]]==malformed(valid['contact'])*2 and
             all('denied' in r for q,r in samples[:-1]) and
             all(r[k]==state[k] for q,r in samples for k in FIELDS),'samples or mutation')
        before=states('before-'+d)
        removed=states('restart-'+d)
        own={d,PAIR[d]}
        active={e['data']['actor'] for e in trace if e['case']=='remove-'+d and e['role']=='start'}
        must(active==own,'isolation')
        for t in LABELS:
            must(before[t]['contacts'] and
                 removed[t]['contacts']==({} if t in own else before[t]['contacts']),'wrong address book')
        xs=[e['data'] for e in trace if e['role']=='exchange' and e['data']['actor']==d]
        must([x['action'] for x in xs]==['delete','add','text'] and
             all(x['targets']==[PAIR[d]] for x in xs[:2]) and set(xs[2]['targets'])==set(LABELS)-{d},'targets')
        must(len(after[d]['rows'])==4 and after[d]['contacts']==after[PAIR[d]]['contacts'],'restored')
    codes=Counter(e['data']['status'] for e in trace if 'http' in e['data'])
    must(len(sent)==20 and max(codes)<500,'transport')
    return dict(real=real,scenario='cards',signed=len(sent),replicas=replicas,head=audit['head'],
        refused=32,removed=4,statuses=dict(codes),trace=ev.sha(folder/'trace.jsonl'),
        end=retired['at'],formal_case_passed=False)


if __name__=='__main__':report(verify)

