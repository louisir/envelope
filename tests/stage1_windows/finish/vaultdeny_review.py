"""Re-check persistence and signed outcomes across a local Windows ACL denial."""
from guarded_review import evidence, transport, report, must, Counter, ev, ALL


def verify(folder,lib):
    read,real,retired,trace,calls=evidence(folder,lib,'vaultdeny')
    denied,=[e['data'] for e in trace if e['role']=='denied']
    must(denied['restored'] and denied['observed_type']=='SecureStoreException' and denied['failure']=='SaveStateUnlockedAsync'
         and denied['before']==denied['after'] and denied['before'],'ACL')
    def snapshots(phase):
        return {d:r for p,d,q,r in calls if p==phase and q['op']=='rows'}
    before=snapshots('before')
    retry=snapshots('retry')
    after=snapshots('reopen')
    must(set(before)==set(retry)==set(after)==ALL,'reopens')
    for d in ALL:
        must(all(before[d][k]==retry[d][k] for k in ('account','device','key','contacts','rows','sent')) and
             before[d]['key']==after[d]['key'] and len(before[d]['rows'])==1 and
             len(after[d]['rows'])==len({m['id'] for m in after[d]['rows']})==5 and
             not any(m['text'].startswith('blocked-') for m in after[d]['rows']),'complete old state')
    replicas,audit,sent=transport(folder,lib,read,trace,after)
    codes=Counter(e['data']['status'] for e in trace if 'http' in e['data'])
    must(len(sent)==15 and max(codes)<500,'delivery')
    return dict(real=real,scenario='vaultdeny',signed=len(sent),replicas=replicas,head=audit['head'],
                files=len(denied['before']),statuses=dict(codes),trace=ev.sha(folder/'trace.jsonl'),
                end=retired['at'],formal_case_passed=False)


if __name__=='__main__':report(verify)

