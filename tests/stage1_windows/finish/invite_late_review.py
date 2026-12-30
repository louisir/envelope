"""Reconcile six invitation histories against the actual receipts and final group records."""
from observe_evidence import evidence
from guarded_review import transport, report, must, Counter, ev, Path
from invite_late import FILES, ACCOUNTS, SLOTS, ROOTS, PAIR, OTHER, POLICIES, D, ALL


def verify(folder, lib):
    read, real, retired, trace, calls = evidence(folder, lib, 'invite_late')
    after = {d:r for p,d,q,r in calls if p=='reopen' and q['op']=='rows'}
    must(set(after)==set(SLOTS), 'reopen')
    replicas, audit, sent = transport(folder, lib, read, trace, after, roots=ACCOUNTS)
    extra = read('candidate')['extra']
    must(set(FILES)<={Path(p).name for p in extra}, 'scope')
    for k,h in extra.items():
        must(ev.sha(Path(__file__).resolve().parents[3]/k)==h, 'changed '+k)
    def events(role,phase):
        return [e['data'] for e in trace if e['role']==role and e['case']==phase]
    def snapshot(phase,actor):
        return next(r for p,d,q,r in calls if p==phase and d==actor and q['op']=='rows')
    must(not snapshot('enroll',D)['groups'], 'preexisting candidate')
    groups = set()
    deferred = []
    for owner in ROOTS:
        peer = OTHER[owner]
        away, back = 'offline-'+owner, 'back-'+owner
        offline = {peer,PAIR[peer]}
        must({e['actor'] for e in events('start',away)}==set(SLOTS)-offline, 'offline')
        updates = events('exchange',away)
        must(len(updates)==9 and all(x['actor']==owner and
             set(x['targets'])==set(SLOTS if i%3==2 else ALL)-{owner} for i,x in enumerate(updates)), 'fanout')
        ids = {k for x in updates for k in x['ids']}
        keys = {after[t]['key'] for t in offline}
        first = [r['sent'] for p,d,q,r in calls if p==away and d==owner and q['op']=='poll'][-1]
        must(len(ids)==39 and sum(sent[i] in keys for i in ids)==18 and
             all((first[i][2]=='delivered')==(sent[i] not in keys) for i in ids),'premature delivery')
        for d in set(SLOTS)-{owner}:
            phase = back if d in offline else away
            expected = {k for k in ids if sent[k]==after[d]['key']}
            series = [r for p,t,q,r in calls if p==phase and t==d and q['op']=='pull']
            done = set()
            for sample in series:
                current = set(sample['received']) & ids
                queue = set(sample.get('queued',[]))
                must(done<=current<=expected and queue==expected-current and
                     not queue.intersection(sample['received']), 'receipt gap')
                if 'quarantine' in sample:
                    repeat = sample['sync']['Duplicates']
                    if repeat:
                        must(done and repeat<=len(expected-done) and
                             sample['sync']['Imported']==len(current-done), 'duplicate bounds')
                    must(not sample['quarantine'] and
                         queue=={k for k,v in sample['outcomes'].items() if v=='Deferred'} and
                         set(sample['outcomes'].values())<={'Deferred','Delivered'}, 'windows quarantine')
                elif 'queued' in sample:
                    must(not sample['sync']['quarantined'] and
                         sample['sync']['deferred_remaining']==len(queue),'pending')
                done = current
                if not queue:
                    break
                deferred.append(len(queue))
            must(len(expected)==(3 if d==D else 9) and expected==done, 'recovery')
        must(sum(p==away and d==D and q.get('kind')=='text' and 'denied' in r
                 for p,d,q,r in calls)==3, 'premature sends')
        turns = events('group_turn',back)
        must([x['kind'] for x in turns]==['accept','text']*2+['accept','endorse','text'], 'turns')
        for policy,x in zip(POLICIES,[t for t in turns if t['kind']=='text']):
            gid = x['gid']
            must(gid not in groups and x['actor']==D and set(x['targets'])==set(ALL), 'new sender')
            groups.add(gid)
            g = snapshot(away,owner)['groups'][gid]
            must(g['name']=='rename-'+policy+owner and g['avatar']=='avatar-'+policy+owner and
                 g['members'][after[D]['account']]!='active', 'invite')
            for d,row in after.items():
                first_group = snapshot(back if d in offline else away,d)['groups'][gid]
                must(all(g[k]==first_group[k] for k in ('name','avatar','log','epoch','members')), 'history')
                end = row['groups'][gid]
                must(end['log']==after[owner]['groups'][gid]['log'] and
                     end['log'][:len(g['log'])]==g['log'] and end['epoch']==len(end['log']) and
                     end['members']=={after[t]['account']:'active' for t in ACCOUNTS} and
                     end['name']==g['name'] and end['avatar']==g['avatar'], 'reopen group')
                must(sum(m['text']==x['marker'] and m['conversation']==gid for m in row['rows'])==1, 'text')
    must(len(sent)==220 and len(groups)==6, 'totals')
    codes = Counter(e['data']['status'] for e in trace if 'http' in e['data'])
    return dict(real=real,scenario='invite_late',signed=len(sent),replicas=replicas,head=audit['head'],
                groups=len(groups),offline=36,queued=sorted(deferred),statuses=dict(codes),
                trace=ev.sha(folder/'trace.jsonl'),end=retired['at'],formal_case_passed=False)


if __name__=='__main__':
    report(verify)
