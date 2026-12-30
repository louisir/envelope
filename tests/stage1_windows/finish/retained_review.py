"""Rebuild the per-device receipts and unique logical-message history after the hold."""
import datetime as dt
from guarded_review import evidence, verify_transport, report, must, Counter, ev, ALL
from guard_round import LABELS, PAIR, OTHER


def verify(folder,lib):
    read,real,retired,trace,calls=evidence(folder,lib,'retained')
    def events(role):return [e['data'] for e in trace if e['role']==role]
    begin,=events('offline')
    finish,=events('elapsed')
    duration=(dt.datetime.fromisoformat(finish['end'])-dt.datetime.fromisoformat(begin['start'])).total_seconds()
    must(abs(duration-finish['ms']/1000)<3,'clock')
    if real:
        must(duration>=1800 and finish['ms']>=1800000 and events('recovery_cpu')[-1]['consecutive']==3,'hold')
    must(not any(e['case']=='hold' and e['role'] in ALL|{'command','start'} for e in trace),'all clients off')
    after={d:r for p,d,q,r in calls if p=='reopen' and q['op']=='rows'}
    must(set(after)==ALL,'restart')
    targets={}
    exchanges=[]
    payloads={}
    for d in LABELS:
        messages=[m for p,t,q,r in calls if t==d and p=='send-'+d and q['op']=='text' for m in q['texts']]
        must(len(messages)==100 and all(m.startswith(f'{d}-{i:03d}-') for i,m in enumerate(messages)),'source')
        payloads.update(dict.fromkeys(messages,d))
        base,=[r for p,t,q,r in calls if p=='resume-'+d and t==d and q['op']=='state']
        must(len(base['messages'])==100 and len(base['sent'])==300 and not base['received'] and
             all(v[1:] == ['replicated','pending'] for v in base['sent'].values()),'pending')
    must(len(payloads)==400,'unique')
    for x in events('exchange'):
        d=x['actor']
        keys=Counter({after[t]['key']:25 for t in ALL-{d}})
        must(x['source']==after[d]['key'] and set(x['targets'])==ALL-{d} and
             len(set(x['ids']))==len(x['ids'])==75 and targets.keys().isdisjoint(x['ids']),'fanout')
        targets.update(dict.fromkeys(x['ids'],x['source']))
        exchanges.append((x['ids'],keys))
    replicas,audit,sent=verify_transport(folder,lib,read,list(after.values()),targets,exchanges,after,set())
    logical={}
    elapsed={}
    for d,r in after.items():
        must(len(r['rows'])==len({m['id'] for m in r['rows']})==400 and
             {m['text'] for m in r['rows']}==set(payloads) and
             set(r['received'])=={i for i,k in sent.items() if k==r['key']},'exact history')
        for m in r['rows']:
            expected='outgoing' if payloads[m['text']][0]==d[0] else 'incoming'
            must(m['direction']==expected and m['peer']==after[OTHER[d]]['account'] and
                 logical.setdefault(m['text'],m['id'])==m['id'],'direction or id')
        pages=[x for x in events('drain') if x['actor']==d]
        must(pages[-1]['remaining']==0 and pages[-1]['count']==300,'drained')
        elapsed[d]=pages[-1]['ms']
    codes=Counter(e['data']['status'] for e in trace if 'http' in e['data'])
    must(len(sent)==1200 and max(codes)<500,'delivery')
    return dict(real=real,scenario='retained',signed=len(sent),replicas=replicas,head=audit['head'],
                messages=400,offline_ms=finish['ms'],sync_ms=elapsed,statuses=dict(codes),
                trace=ev.sha(folder/'trace.jsonl'),end=retired['at'],formal_case_passed=False)


if __name__=='__main__':report(verify)

