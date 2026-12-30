"""Independent verification of D4 participant logs, signed receipts and HA state."""
import sys
import json
from collections import Counter
from contextlib import closing
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[4]))
from scripts import acceptance_evidence as ev


def must(ok,what):
    if not ok:raise ValueError(what)


def verify(f,library):
    def read(name):
        return ev.read(f/(name+'.json'))
    all_devices={'U-A','U-W','V-A','V-W'}
    c=read('candidate')
    real=bool(c['vm'])
    retired=read('retired')
    freeze=c['frozen']
    must(real==retired['vm'] and not c['probe'] and read('devices')['real']==real,'type')
    must(freeze['files']['envelope_ffi.dll']==ev.sha(library),'library')
    if real:
        must(read('vm-hashes')==freeze['files'] and freeze==ev.read(f.parent/'freeze.json'),'freeze')
        must(set(retired['phones'])=={'U-A','V-A'},'retirement')
    rows=[ev.loads(l) for l in (f/'trace.jsonl').read_text(encoding='utf8').splitlines()]
    must(all('error' not in e['data'] and e['data'].get('exit',0)==0 for e in rows),'worker error')
    def events(role,phase=None):
        return [x['data'] for x in rows if x['role']==role and (phase is None or x['case']==phase)]
    def replies(role,phase):
        return [r['reply'] for r in events(role,phase) if 'reply' in r]
    def last(role,phase):
        return replies(role,phase)[-1]
    if real:must(any(x.get('vm_tcp') for x in events('preflight')),'LAN')
    offline=set(c['offline'])
    online=all_devices-offline
    must(set(events('offline')[0]['devices'])==offline==set(events('recover')[0]['devices']),'offline interval')
    sessions={p:all_devices for p in ('accounts','baseline','reread')}
    mode=c.get('md18')
    restart=mode=='restart'
    absent_phases=('accumulate',) if mode else ('independent','restarted')
    sessions.update({p:online for p in (*absent_phases,'settle')})
    start,=[r['mono'] for r in rows if r['role']=='offline']
    end,=[r['mono'] for r in rows if r['role']=='recover']
    must(end>start and not any(start<r['mono']<end and
         (r['role'] in offline or (r['role']=='start' and r['data']['actor'] in offline)) for r in rows),'offline activity')
    must(all(start<r['mono']<end for r in rows if r['role']=='dispatch' and r['case']!='baseline'),'offline dispatch')
    if mode:
        target,=offline
        must(mode in ('automatic','manual','restart') and (not real or end-start>=1800*10**9),'offline duration')
        if restart:sessions['pause-'+target]={target}
    else:
        must(len(offline) in (1,2) and len({d[-1] for d in offline})==1,'independent role')
        senders={d for d in online if d[-1]!=next(iter(offline))[-1]}
        if real and 'V-W' in senders and c.get('manifest'):
            for phase in absent_phases:
                times=events('sample',phase)
                must([s['index'] for s in times]==list(range(7)) and
                    all(s['actor']=='V-W' and s['phase']==phase and 0<=s['after']-s['before']<5000
                        and s['before']-30000<s['remote']<s['after']+30000 for s in times),'VM clock')
    for d in offline:sessions['restore-'+d]={d}
    stores={s['actor']:s['store'] for s in events('start','accounts')}
    must(len(set(stores.values()))==4,'isolated stores')
    for phase,actors in sessions.items():
        starts=events('start',phase)
        must(len(starts)==len(actors) and set(s['actor'] for s in starts)==actors,phase+' sessions')
        for s in starts:
            d=s['actor']
            must(s['store']==stores[d] and s['fresh']==(phase=='accounts'),'store')
            rec=events(d,phase)
            must([x['exit'] for x in rec if 'exit' in x]==[0] and
                 [x['bound'] for x in rec if 'ready' in x]==[phase!='accounts'],'worker lifetime')
    for d in offline:
        must(not any(events(d,phase) for phase in absent_phases),'offline worker')
    final={d:last(d,'reread') for d in all_devices}
    keys={d:r['key'] for d,r in final.items()}
    must(len(set(keys.values()))==4 and len({r['device'] for r in final.values()})==4,'independent device keys')
    must(final['U-A']['account']==final['U-W']['account']!=final['V-A']['account']==final['V-W']['account'],'roots')
    for d in all_devices:
        must(final[d]['primary']==(d in ('U-A','V-W')) and final[d]['version']==2,'authority')
        for x in events(d):
            r=x.get('reply',{})
            if 'account' in r:
                must(all(r[k]==final[d][k] for k in ('key','device','account','primary','bound')),'identity changed')
    counts={'baseline':1,'independent':100 if real else 2,'restarted':10 if real else 1}
    if mode:
        counts={'baseline':1,'accumulate':{d:20 if d[0]==target[0] else 50 for d in online}}
    texts={}
    byid={}
    source_counts=Counter()
    for phase,n in counts.items():
        devices=all_devices if phase=='baseline' else online
        dispatched=Counter()
        for t in events('dispatch',phase):
            d=t['actor']
            must(d in devices and set(t['online'])==devices,'online participants')
            dispatched[d]+=len(t['texts'])
            source_counts[d]+=len(t['texts'])
            for text in t['texts']:
                must(text not in texts and text.startswith('D4-'),'text id')
                texts[text]=d
            for eid in t['ids']:
                must(eid not in byid,'duplicate envelope')
                byid[eid]=d
        sources=devices if phase=='baseline' or mode else senders
        must(dispatched==Counter(n if isinstance(n,dict) else {d:n for d in sources}),'phase totals')
        for d in devices:
            expected=[[text,'outgoing' if d[0]==actor[0] else 'incoming'] for text,actor in texts.items()]
            must(sorted(x[:2] for x in last(d,phase)['messages'])==sorted(expected),'phase history '+d)
    expected_catchup=len(texts)-4
    paging={}
    for d in offline:
        phases=(['pause-'+d] if restart else [])+['restore-'+d]
        rr=[v for p in phases for v in replies(d,p)]
        must(rr[0]['messages']==last(d,'baseline')['messages'] and len(rr[0]['messages'])==4,'old state')
        if c.get('manifest'):
            expected=read('expected-'+d)
            must(expected['actor']==d and expected['key']==keys[d] and expected['pending']==
                 sorted(set(final[d]['received'])-set(rr[0]['received'])) and expected['messages']==
                 [[t,'outgoing' if s[0]==d[0] else 'incoming'] for t,s in list(texts.items())[4:]],'offline manifest')
        if restart:
            before=last(d,phases[0])
            after=replies(d,phases[1])[0]
            must(4<len(before['messages'])<len(texts) and before['messages']==after['messages']
                 and set(before['received'])==set(after['received']),'persistent restart position')
        pages=[a for p in phases for a in events('page',p)]
        must(pages[-1]['cumulative']==expected_catchup and sum(p['received'] for p in pages)==expected_catchup,'recovery')
        rec=[v for p in phases for v in events(d,p)]
        pulls=[x for x in rec if x.get('http','').endswith('/pull')]
        must(len(pulls)>=(expected_catchup+49)//50 and all(x['status']==200 for x in pulls),'pagination')
        paging[d]=dict(requests=len(pulls),recovered=expected_catchup,elapsed_ms=pages[-1]['elapsed_ms'])
        confirmed=0
        redeliveries=0
        for i,reply in enumerate(rr):
            stats=reply.get('sync',{})
            if 'Acknowledged' not in stats:continue
            if stats['Duplicates']:
                must(stats['Pulled']==stats['Duplicates']==expected_catchup-confirmed and stats['Imported']==0
                     and stats['Acknowledged']>0 and reply['messages']==rr[i-1]['messages']
                     and len(reply['messages'])==len(texts) and reply['received']==rr[i-1]['received'],
                     'unexpected transport duplicate')
                redeliveries+=stats['Duplicates']
            confirmed+=stats['Acknowledged']
        if 'Acknowledged' in rr[-1].get('sync',{}):
            must(confirmed==expected_catchup and rr[-1]['sync']['Pulled']==0,'outstanding receipts')
            paging[d].update(acknowledged=confirmed,refetched=redeliveries)
        if freeze.get('relay_profile')=='release':
            must(rr[-1]['sync'].get('pulled',rr[-1]['sync'].get('Pulled'))==0,'final empty pull')
            if 'acked' in rr[-1]['sync']:
                confirmed=sum(v.get('sync',{}).get('acked',0) for v in rr)
                must(confirmed==expected_catchup,'Android receipt total')
                paging[d].update(acknowledged=confirmed)
            begin=next(e['mono'] for e in rows if e['role']=='command' and e['case']==phases[0]
                       and e['data']['actor']==d and e['data']['op']!='state')
            finish=max(e['mono'] for e in rows if e['role']==d and e['case']==phases[-1] and 'reply' in e['data'])
            paging[d].update(empty_ms=(finish-begin)//10**6)
            if real and not restart:
                first=next((a['elapsed_ms'] for a in rec if a.get('committed')==100),None)
                must(first is not None and 0<=first<=pages[-1]['elapsed_ms'],'first 100 observation')
                paging[d].update(first100_ms=first,within_10s=first<=10000)
        if mode:
            syncs=[a['op'] for p in phases for a in events('command',p) if a['op']!='state']
            must(syncs[-1]=='pull' and (syncs[:len(pages)]==['manual']*len(pages) and all(a=='pull' for a in syncs[len(pages):]) if mode=='manual'
                else all(a in ('pull','pause') for a in syncs[:-1])),'sync mode')
            raw=[a for a in rec if 'page_count' in a]
            sizes=[a['page_count'] for a in raw]
            must(len(sizes)==len(pulls) and sum(sizes)==120+redeliveries and all(0<=n<=50 for n in sizes)
                 and not raw[-1].get('next_cursor') and sizes[-1]==0,'page sizes')
            primary=[]
            for a in raw:
                primary.append(a)
                if sum(v['page_count'] for v in primary)>=120:break
            cursors=[a['next_cursor'] for a in primary if a.get('next_cursor')]
            must(sum(v['page_count'] for v in primary)==120 and len(cursors)>=2 and
                 len(set(cursors))==len(cursors),'cursor progress')
            marks=[a['elapsed_ms'] for a in rec if a.get('committed')==100]
            paging[d].update(page_sizes=sizes,cursors=len(cursors),
                first100_ms=marks[0] if marks and not restart else None,
                checkpoint=len(before['messages'])-4 if restart else None)
            if not restart:must(marks,'missing first 100 timestamp')
    sent={}
    received={}
    for d,r in final.items():
        expected=[[text,'outgoing' if d[0]==actor[0] else 'incoming'] for text,actor in texts.items()]
        must(sorted(x[:2] for x in r['messages'])==sorted(expected),'persistent history '+d)
        must(len(r['sent'])==3*source_counts[d],'actor fanout')
        for eid,v in r['sent'].items():
            must(eid not in sent and byid[eid]==d and v[2]=='delivered','sender')
            sent[eid]=v[0]
        for eid in r['received']:
            must(eid not in received,'duplicate received')
            received[eid]=keys[d]
    must(sent==received and set(sent)==set(byid),'device delivery sets')
    for t in events('dispatch'):
        must(Counter(received[i] for i in t['ids'])==
             Counter({keys[x]:len(t['texts']) for x in all_devices-{t['actor']}}),'recipient selection')
    audit=read('audit')
    must(audit==read('host-inventory') and audit['verified'] and audit['result_guards_verified']==len(sent)
        and sorted(audit['ids'])==sorted(sent) and not audit['direct_ids'],'host evidence')
    native=ev.NativeVerifier(library)
    prior=None
    replicas={}
    for path in (f/'private').rglob('*.sqlite3'):
        inv=ev.collect('server',path,path.stem,f.name,'NET-01')
        scope=inv['scope']
        must(scope['node_id']==path.stem and scope['cluster_id']==read('relay')['config']['cluster_id']
            and int(scope['applied_index'])==audit['head'],'scope')
        table={}
        for row in inv['records']:
            b,r=row['binding'],row['result']
            eid=b['envelope_id']
            must(eid not in table and b['sender_key_id']==keys[byid[eid]] and b['recipient_key_id']==received[eid]
                and row['terminal'] and int(r['received_at'])<int(b['not_after']),'binding')
            must(native.call(op='verify_result',contact=row['contact'],binding=b,result=r)['outcome']=='delivered','signature')
            table[eid]=(b,r)
        must(set(table)==set(byid) and (prior is None or table==prior),'copies')
        prior=table
        _,conn=ev.db_read(path)
        with closing(conn):
            must(conn.execute('pragma quick_check').fetchone()[0]=='ok','sqlite')
            seen=set()
            for value,terminal in conn.execute("select value,terminal from ha_objects where kind='recipient_result'"):
                guard=ev.loads(value)
                r=guard['result']
                eid=r['envelope_id']
                must(terminal and eid not in seen and table[eid][1]==r and guard['recipient_contact']['key_id']==sent[eid],'receipt')
                seen.add(eid)
            must(seen==set(sent),'receipt set')
        replicas[path.stem]=inv['source_sha256']
    must(set(replicas)=={'S1','S2'},'dual replicas')
    return dict(real=real,md18=mode,offline_ms=(end-start)//10**6,online=sorted(online),offline=sorted(offline),counts=counts,texts=len(texts),
        verified=len(sent),replicas=replicas,catchup=paging,head=audit['head'],
        statuses=dict(Counter(e['data']['status'] for e in rows if 'http' in e['data'])),
        trace=ev.sha(f/'trace.jsonl'),end=retired['at'])


if __name__=='__main__':
    folder,lib=map(Path,sys.argv[1:])
    proof=verify(folder,lib)
    ev.write_new(folder/'verified.json',proof)
    print(json.dumps(proof))
