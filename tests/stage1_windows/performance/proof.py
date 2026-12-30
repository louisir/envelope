"""D6 evidence only. Never join earlier campaigns into the current measurement."""
from collections import Counter
from math import ceil
from pathlib import Path
import argparse
import os
import sys
import statistics

HERE=Path(__file__).resolve().parent
REPO=HERE.parents[2]
sys.path.insert(0,str(REPO/'scripts'))
import acceptance_live_offline as offline
import acceptance_live_monotonic as mono
import acceptance_live_archive as archive
from acceptance_evidence import read, write_new, sha

BASE=Path(os.environ['LOCALAPPDATA'])/'EnvelopeAcceptance'


def need(value,what):
    if not value: raise ValueError(what)


def distribution(us,limit):
    values=sorted(us)
    need(all(type(x) is int and x>0 for x in values),'bad duration')
    p95=values[ceil(.95*len(values))-1]
    return dict(n=len(values),median_ms=statistics.median(values)/1000,p95_ms=p95/1000,
                max_ms=values[-1]/1000,over=sum(x>limit*1000 for x in values),passed=p95<=limit*1000)


def performance(path):
    need(read(path/'phones-stopped.json')==dict.fromkeys(archive.PHONES,True),'phone retirement')
    need(read(path/'retired.json')['vm'],'VM retirement')
    a,b=[read(path/(name+'.json')) for name in ('before','after')]
    need(b['aligned'] and not any(b[x] for x in ('added','removed','changed','regressions')) and
         archive.audit_inventory(a)==archive.audit_inventory(b) and
         b['baseline_sha256']==sha(path/'before.json'),'mailbox not quiet')
    stats={}
    for d in archive.ALL:
        need(read(path/'00'/(d+'.json'))['count']==10000,'seed')
        data=[read(path/f'{i:02}'/(d+'.json')) for i in range(1,31)]
        need(len({r['session'] for r in data})==30,'restart count')
        page=100 if d in archive.PC else 50
        need(all(r['ok'] and r['rows']==10000 and (r['first'],r['second'])==(page,2*page) for r in data),'page counts')
        metrics={k:distribution([r[k+'_us'] for r in data[:n]],limit)
                 for k,n,limit in [('interactive',20,5000),('open',30,2000),('page',30,1000)]}
        metrics['rss_max']=max(r['rss'] for r in data)
        for k in ('cpu_ms','cpu_ticks','battery','db_bytes','profile_bytes'):
            if k in data[0]:
                metrics[k]=dict(first=data[0][k],last=data[-1][k],peak=max(r[k] for r in data))
        stats[d]=metrics
    return dict(devices=stats,host_cpu_max=max(read(path/f'{i:02}/finished.json')['cpu'] for i in range(1,31)),
                formal_case_passed=False,hashes={p.relative_to(path).as_posix():sha(p) for p in path.rglob('*.json')})


def viewport(batch):
    result=offline.analyze(batch)
    need(result['offline']=='V-A' and result['duration_sufficient'] and
         result['verified']==300 and not result['driver_failure'] and
         result['monotonic']['last_store_upper_ms']<=10000,'recovery')
    sweep=read(batch/'viewport.json')
    need(sweep['active'] and sweep['ok'] and sweep['chat_open'] and sweep['tls']=='pinned' and
         sweep['awaiting_visible']==0 and sweep['awaiting_ack']==0,'unfinished view')
    start=sweep['begin']['mono_ms']
    end=sweep['end']['mono_ms']
    session=sweep['begin']['mono_session']
    need(session==sweep['end']['mono_session'] and 0<=start<=end,'view process')
    plan=read(batch/'plan.json')['samples']
    rows=read(batch/'events.json')['V-A']
    groups={t:[e for e in rows if e['type']==t and e.get('text') in plan]
            for t in ('stored','visible','ack','receive')}
    samples=Counter(plan.keys())
    need(len(samples)==100 and all(Counter(e['text'] for e in es)==samples for es in groups.values()),
         'each message must be stored, visible and acknowledged exactly once')
    ids={e['envelope_id'] for e in groups['stored']}
    listed=[r for r in read(batch/'ui-source.json')['rows'] if r['envelope_id'] in ids]
    need(len(ids)==100 and Counter(r['envelope_id'] for r in listed)==Counter(ids),'projection coverage')
    stamps=[]
    for name in samples:
        store,visible,ack,done=[next(e for e in es if e['text']==name) for es in groups.values()]
        projection=next(e for e in listed if e['envelope_id']==store['envelope_id'])
        for key in ('envelope_id','logical_message_id','direction','mono_session'):
            need(all(row[key]==store[key] for row in (visible,ack,done,projection)),'binding')
        painted=visible['visible_mono_ms']
        need(store['mono_session']==session and store['stored_mono_ms']<=painted<=end and
             store['stored_mono_ms']<=ack['ack_mono_ms']<=start and
             done['visible_mono_ms']==painted and done['ack_mono_ms']==ack['ack_mono_ms'],'time order')
        stamps.append(painted)
    # Equal-millisecond observations are ambiguous. Cross-check the actual
    # count recorded immediately before the first programmatic scroll.
    before=100-sweep['before']
    need(sum(t<start for t in stamps)<=before<=sum(t<=start for t in stamps),'view boundary')
    return dict(total=len(stamps),before_scroll=before,during_scroll=sweep['before'],
                steps=sweep['steps'],duration_ms=end-start,session=session,
                viewport_sha256=sha(batch/'viewport.json'),recovery=result)


def restart(batch,after_restart):
    a=read(batch/'after.json')
    b=read(after_restart/'after.json')
    need(b['aligned'] and not any(b[x] for x in ('added','removed','changed','regressions')) and
         archive.audit_inventory(a)==archive.audit_inventory(b) and
         b['baseline_sha256']==sha(after_restart/'before.json'),'restart mailbox')
    plan=read(batch/'plan.json')
    check=read(after_restart/'plan.json')
    need(check['samples']=={} and all(plan[k]==check[k] for k in ('hashes','build','apk_sha256')),'version drift')
    events=read(batch/'events.json')
    before=read(batch/'start-events.json')
    current=read(after_restart/'recovery-events.json')
    samples=plan['samples']
    long_history=plan['build'] in ('windows-live-v32','windows-live-v33')
    if long_history:
        need(Counter(samples.values())==Counter(dict.fromkeys(archive.ALL,100)),'source coverage')
    inventory=a['replicas']['S1']['inventory']
    expected={d:{} for d in archive.ALL}
    used=set()
    for marker,sender in samples.items():
        event,=[e for e in events[sender] if e.get('text')==marker and e['type']=='send']
        ids=set(event['envelope_ids'].values())
        need(len(ids)==3 and not used.intersection(ids),'duplicate fanout')
        used.update(ids)
        need({inventory[i]['recipient'] for i in ids}==set(archive.ALL)-{sender} and
             all(inventory[i]['sender']==sender and inventory[i]['verified_delivered'] for i in ids),'wrong delivery')
        for d in archive.ALL:
            valid=ids if d==sender else {i for i in ids if inventory[i]['recipient']==d}
            expected[d][marker]=(event['logical_message_id'],valid,'incoming' if sender[0]!=d[0] else 'outgoing')
    need(used==set(a['added']),'unexpected envelopes')
    result={}
    for d,rows in expected.items():
        if d in archive.PC:
            snap=read(after_restart/(d+'-inspect.json'))
            need(snap['preexisting_count']==snap['message_count'] and not snap['duplicate_logical_messages']
                 and not snap['duplicate_envelopes'],'duplicate on disk')
            items=[x for x in snap['messages'] if x['text'] in rows]
            result[d]=dict(reopened=snap['message_count'])
            if long_history:
                total=snap['size_profile']['messages_count']
                need(total==read(batch/(d+'-inspect.json'))['size_profile']['messages_count']==5300,
                     'Windows history changed')
                result[d]['local_total']=total
        else:
            snap=read(after_restart/(d+'-loaded.json'))
            need(snap['tls']=='pinned' and snap['active'] and snap['chat_open'] and snap['chat_rows']>0,'phone startup')
            need(current[d][:len(events[d])]==events[d],'changed previous events')
            items=[x for x in current[d] if x['text'] in rows and x['type'] in ('stored','send')]
            result[d]=dict(reopened_page=snap['chat_rows'])
            if long_history:
                need(snap['local_total']==5300 and snap['chat_rows']==50,'Android history changed')
                result[d]['local_total']=snap['local_total']
        need(Counter(x['text'] for x in items)==Counter(rows.keys()),'message set')
        for x in items:
            key,ids,direction=rows[x['text']]
            need(x['logical_message_id']==key and (x.get('type')=='send' or
                 (x['direction']==direction and x['envelope_id'] in ids)),'message binding')
        need(not any(e['text'] in rows for e in before[d]),'reused samples')
        result[d]['matched']=len(items)
    return dict(devices=result,verified=len(used),formal_case_passed=False,
                after=sha(batch/'after.json'),restart=sha(after_restart/'after.json'))


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('mode',choices=['n3','lan','history','ui','viewport'])
    parser.add_argument('out',type=Path)
    parser.add_argument('--batch',type=Path)
    parser.add_argument('--check',type=Path)
    args=parser.parse_args()
    if args.mode=='ui':data=performance(args.batch)
    elif args.mode=='viewport':data=viewport(args.batch)
    elif args.mode=='n3':data=offline.analyze(args.batch)
    elif args.mode=='lan':data=mono.analyze(args.batch)
    else:data=restart(args.batch,args.check)
    write_new(args.out,data)
    print('verified',args.mode)

