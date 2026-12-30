"""Verify actual per-device contact state, stop boundaries, and terminal delivery."""
from guarded_review import evidence, transport, report, must, Counter, ev, Path
from offline_book import FILES, LABELS, PAIR, OTHER


def verify(folder,lib):
    read,real,retired,trace,calls = evidence(folder, lib, 'offline_book')
    extra = read('candidate')['extra']
    must(set(FILES)<={Path(p).name for p in extra}, 'inventory')
    for k,h in extra.items():
        must(ev.sha(Path(__file__).resolve().parents[3]/k)==h,'changed '+k)
    after = {d:r for p,d,q,r in calls if p=='reopen' and q['op']=='rows'}
    must(set(after)==set(LABELS),'reopen')
    replicas,audit,sent = transport(folder,lib,read,trace,after)
    expected = {}
    for actor in LABELS:
        mate = PAIR[actor]
        pair = {actor,mate}
        key = after[OTHER[actor]]['account']
        away = 'away-'+actor
        must([e['data']['actor'] for e in trace if e['case']==away and e['role']=='start']==[actor], 'offline')
        records = [(q['op'],r['contacts']) for p,d,q,r in calls if p==away and q['op']!='poll']
        must(records==[('add',{key:'add-'+actor}),('edit',{key:'edit-'+actor}),('delete',{})],'sequence')
        xs = [e['data'] for e in trace if e['role']=='exchange' and e['case']==away]
        ids = {i for x in xs for i in x['ids']}
        must(len(ids)==3 and all(sent[i]==after[mate]['key'] for i in ids),'sync scope')
        last = [r for p,d,q,r in calls if p==away and q['op']=='poll'][-1]
        must(all(last['sent'][i][2]!='delivered' for i in ids),'premature')
        back = [(d,q,r) for p,d,q,r in calls if p=='catchup-'+actor]
        must(all(not r['contacts'] for _,_,r in back) and
             not ids.intersection(back[0][2]['received']) and ids<=set(back[1][2]['received']), 'delete')
        reboot = [(d,q,r) for p,d,q,r in calls if p=='restart-'+actor]
        must({d for d,_,_ in reboot[:2]}==pair and not any(r['contacts'] for _,_,r in reboot[:2]),'restart')
        msg, = [q['texts'][0] for d,q,r in reboot if q['op']=='text' and d==actor and q['key']==key]
        for t,row in after.items():
            must(sum(m['text']==msg for m in row['rows'])==1,'continuation')
        for t in pair:
            expected[t] = {key:'new-'+mate}
    must(len(sent)==40 and all(after[d]['contacts']==expected[d] and len(after[d]['rows'])==4
                               for d in LABELS),'final state')
    codes = Counter(e['data']['status'] for e in trace if 'http' in e['data'])
    return dict(real=real,scenario='offline_book',signed=len(sent),replicas=replicas,head=audit['head'],
                editors=4,offline=12,statuses=dict(codes),trace=ev.sha(folder/'trace.jsonl'),
                end=retired['at'],formal_case_passed=False)


if __name__=='__main__':
    report(verify)
