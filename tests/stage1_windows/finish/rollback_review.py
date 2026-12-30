from guarded_review import evidence, transport, must, report, Counter, ev
from rollback import PHONES, WRITER, ALL, START, LABELS


def verify(folder,lib):
    read,real,retired,trace,calls=evidence(folder,lib,'rollback')
    after={d:r for p,d,q,r in calls if p=='reopen' and q['op']=='rows'}
    must(real and set(after)==set(ALL),'devices')
    replicas,audit,sent=transport(folder,lib,read,trace,after,roots=START)
    gid,=after[WRITER]['groups']
    for d in PHONES:
        upgrades=[(q['old'],r['migration']) for p,t,q,r in calls if t==d and q['op']=='migrate']
        must([v for v,m in upgrades]==[11,13],'fixtures')
        for version,m in upgrades:
            z=m['after']
            must(m['old']==version and m['before']==z and z['version']==15 and z['schema_ok'] and z['quick']=='ok'
                 and z['cipher'] and z['messages']>=2 and z['contacts']>=2 and z['groups']==1
                 and z['group_members']==3 and z['group_events']>=3 and z['relay_ha_result_outbox']>0,'migration')
    for table in ('messages','group_events'):
        private=table=='messages'
        deny='deny-'+table
        resume='recover-'+table
        devices=LABELS if private else ALL
        action,=[q for p,t,q,r in calls if p==deny and t==WRITER and q['op'] in ('text','group')]
        marker=action['texts'][0] if private else action['value']
        e,=[e['data'] for e in trace if e['case']==deny and e['role']=='exchange']
        must(e['actor']==WRITER and set(e['targets'])==set(devices)-{WRITER},'audience')
        state=[r for p,t,q,r in calls if t==WRITER and q['op']=='poll' and p==deny][-1]
        for d in PHONES:
            mid,=[i for i in e['ids'] if sent[i]==after[d]['key']]
            r,=[r for p,t,q,r in calls if p==deny and t==d and q['op']=='denyWrite' and q['table']==table]
            x=r['sync']
            must(r['aborts']==1 and r['before']==r['after'] and r['after']['quick']=='ok' and
                 x['pulled']==x['deferred_remaining']==1 and x['imported']==x['acked']==x['quarantined']==0
                 and r['waiting']==[mid] and mid not in r['received'] and state['sent'][mid][2]=='pending','rollback')
            first,=[z for p,t,q,z in calls if p==resume and t==d and q.get('gap')]
            final,=[z for p,t,q,z in calls if p==resume and t==d and q['op']=='pull']
            must(first['queued']==[mid] and mid not in first['received'] and final['sync']['imported']==1 and
                 not final['sync']['deferred_remaining'] and final['sync']['acked']==1 and
                 mid in final['received'],'restart')
            if private:must(not any(m['text']==marker for m in r['rows']),'partial message')
            else:must(r['groups'][gid]['name']=='original','partial control')
        for d in ALL:
            if private:must(sum(m['text']==marker for m in after[d]['rows'])==int(d in devices),'single message')
            else:must(after[d]['groups'][gid]['name']==marker and
                      after[d]['groups'][gid]['log']==after[WRITER]['groups'][gid]['log'],'control')
    codes=Counter(e['data']['status'] for e in trace if 'http' in e['data'])
    must(len(sent)==26 and max(codes)<500,'transport')
    return dict(real=True,scenario='rollback',signed=len(sent),replicas=replicas,head=audit['head'],
        aborts=4,migrations=4,statuses=dict(codes),trace=ev.sha(folder/'trace.jsonl'),
        end=retired['at'],formal_case_passed=False)


if __name__=='__main__':report(verify)

