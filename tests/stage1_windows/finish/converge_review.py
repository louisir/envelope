"""Recheck control delivery and subsequent traffic after one account was offline."""
from pathlib import Path
from guarded_review import evidence, transport, report, must, Counter, ev
from guard_round import LABELS, ROOTS, PAIR, OTHER
from group_round import ALL, START


def verify(folder,lib):
    read,real,retired,trace,calls=evidence(folder,lib,'reconnect_group')
    after={d:r for p,d,q,r in calls if p=='reopen' and q['op']=='rows'}
    must(set(after)==set(ALL),'reopen')
    replicas,audit,sent=transport(folder,lib,read,trace,after,roots=START)
    for k,h in read('candidate')['extra'].items():
        must(ev.sha(Path(__file__).resolve().parents[3]/k)==h,'changed '+k)
    events=lambda role,phase:[e['data'] for e in trace if e['role']==role and e['case']==phase]
    negative=[(d,q,r) for p,d,q,r in calls if p=='enroll' and q['negative']]
    must(len(negative)==18 and all('denied' in r for _,_,r in negative),'non-owner refused')
    seen=set()
    recovery=[]
    for owner in ROOTS:
        peer=OTHER[owner]
        offline={peer,PAIR[peer]}
        away='offline-'+owner
        back='back-'+owner
        must({e['actor'] for e in events('start',away)}==set(ALL)-offline,'offline')
        updates=events('exchange',away)
        must(len(updates)==6 and all(x['actor']==owner and set(x['targets'])==set(ALL)-{owner}
            for x in updates),'fanout')
        ids={k for x in updates for k in x['ids']}
        initial=[r['sent'] for p,d,q,r in calls if p==away and d==owner and q['op']=='poll'][-1]
        keys={after[d]['key'] for d in offline}
        must(len(ids)==24 and sum(sent[i] in keys for i in ids)==12 and
             all((initial[i][2]=='delivered')==(sent[i] not in keys) for i in ids),'no premature delivery')
        for d in sorted(set(ALL)-{owner}):
            phase=back if d in offline else away
            require_ids={k for k in ids if sent[k]==after[d]['key']}
            series=[r for p,t,q,r in calls if p==phase and t==d and q['op']=='pull']
            must(len(require_ids)==6 and series,'missing controls')
            seen_ids=set()
            deferred=[]
            for sample in series:
                complete=set(sample['received']) & ids
                queue=set(sample.get('queued',[]))
                must(seen_ids<=complete<=require_ids,'lost or misrouted control')
                must(not queue.intersection(sample['received']) and queue==require_ids-complete,'queue vs receipts')
                if queue:
                    must(sample['sync']['deferred_remaining']==len(queue),'deferred count')
                if 'queued' in sample:
                    must(not sample['sync']['quarantined'],'quarantine')
                deferred.append(len(queue))
                seen_ids=complete
                if not queue:break
            must(seen_ids==require_ids and len(deferred)<=4,'convergence')
            recovery.append(dict(actor=d,phase=phase,remaining=deferred))
        turns=events('group_turn',back)
        must(len(turns)==3,'three policies')
        for item,policy in zip(turns,('normal','verified','consensus')):
            gid=item['gid']
            must(gid not in seen and item['actor']==peer and item['kind']=='text','new text')
            seen.add(gid)
            audience=set(LABELS if policy=='verified' else ALL)
            must(set(item['targets'])==audience-{peer},'post recovery audience')
            for d,row in after.items():
                g=row['groups'][gid]
                must(g['name']=='rename-'+policy+owner and g['avatar']=='avatar-'+policy+owner and
                     g['active'] and g['log']==after[owner]['groups'][gid]['log'] and
                     g['epoch']==len(g['log']),'converged group')
                must(sum(m['text']==item['marker'] for m in row['rows'])==int(d in audience),'post recovery data')
    must(len(sent)==142 and len(seen)==6,'inventory')
    codes=Counter(e['data']['status'] for e in trace if 'http' in e['data'])
    return dict(real=real,scenario='reconnect_group',signed=len(sent),replicas=replicas,
        head=audit['head'],groups=len(seen),negative=len(negative),deferred=24,
        recovery=sorted(recovery,key=lambda r:r['actor']),statuses=dict(codes),
        trace=ev.sha(folder/'trace.jsonl'),end=retired['at'],formal_case_passed=False)


if __name__=='__main__':report(verify)
