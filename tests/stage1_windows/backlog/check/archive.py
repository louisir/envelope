"""Independent MD-15 audit of durable records after a relay-close error.

This report cannot stand in for the live result_inbox inventory. It never
creates a host audit or a standard verified.json file.
"""
import datetime as dt
import json
import subprocess
import sys
from collections import Counter, defaultdict, deque
from contextlib import closing
from pathlib import Path

from verify import ev, must


def archived(folder, library, checker):
    def read(name):
        return ev.read(folder/(name+'.json'))

    rows=[ev.loads(s) for s in (folder/'trace.jsonl').read_text(encoding='utf8').splitlines()]
    cfg=read('candidate')
    frozen=cfg['frozen']
    must(cfg['vm'] and not cfg['probe'] and not cfg['md18'] and read('devices')['real'],'real MD-15')
    must(frozen==ev.read(folder.parent/'freeze.json') and read('vm-hashes')==frozen['files']
         and ev.sha(library)==frozen['files']['envelope_ffi.dll'],'candidate')
    must('expired or not yet valid' in (folder/'relay.log').read_text(encoding='utf8')
         and not (folder/'audit.json').exists(),'require original relay error')
    must(set(read('retired')['phones'])=={'U-A','V-A'} and read('retired')['vm'],'retired')
    must(all('error' not in x['data'] and not x['data'].get('exit') for x in rows if x['role']!='host'),'client error')
    roles={'U-A','U-W','V-A','V-W'}
    target,=cfg['offline']
    active=roles-{target}
    sources={d for d in active if d[-1]!=target[-1]}

    def events(role,phase=None):
        return [x['data'] for x in rows if x['role']==role and (phase is None or x['case']==phase)]
    def states(d,phase):
        return [x['reply'] for x in events(d,phase) if 'reply' in x]
    states_end={d:states(d,'reread')[-1] for d in roles}
    keys={d:v['key'] for d,v in states_end.items()}
    must(len(set(keys.values()))==4 and len({v['device'] for v in states_end.values()})==4,'unique identities')
    must(states_end['U-W']['account']==states_end['U-A']['account']!=
         states_end['V-W']['account']==states_end['V-A']['account'],'account pairing')
    stores={a['actor']:a['store'] for a in events('start','accounts')}
    for phase,actors in [('accounts',roles),('baseline',roles),('independent',active),('restarted',active),
                         ('restore-'+target,{target}),('settle',active),('reread',roles)]:
        starts=events('start',phase)
        must(len(starts)==len(actors) and {s['actor'] for s in starts}==actors,'phase '+phase)
        for s in starts:
            d=s['actor']
            must(s['fresh']==(phase=='accounts') and stores[d]==s['store'],'store identity')
            must([e['exit'] for e in events(d,phase) if 'exit' in e]==[0],'exit')
            for state in states(d,phase):
                if 'account' in state:
                    must(all(state[k]==states_end[d][k] for k in ('device','key','account','primary','bound')),'identity drift')
    start,=[x['mono'] for x in rows if x['role']=='offline']
    end,=[x['mono'] for x in rows if x['role']=='recover']
    must(end>start and not any(x['role']==target for x in rows if start<x['mono']<end),'offline interval')
    texts={}
    sent={}
    received={}
    for phase,actors,count in [('baseline',roles,1),('independent',sources,100),('restarted',sources,10)]:
        totals=Counter()
        for item in events('dispatch',phase):
            d=item['actor']
            n=len(item['texts'])
            totals[d]+=n
            for value in item['texts']:
                must(value not in texts,'duplicate text')
                texts[value]=d
            must(len(item['ids'])==n*3,'fanout')
            for eid in item['ids']:
                must(eid not in sent,'duplicate id')
                sent[eid]=d
        must(totals==Counter({d:count for d in actors}),'counts')
        for d in (roles if phase=='baseline' else active):
            expected=[[t,'incoming' if s[0]!=d[0] else 'outgoing'] for t,s in texts.items()]
            must(sorted(m[:2] for m in states(d,phase)[-1]['messages'])==sorted(expected),'phase history')
    for d,state in states_end.items():
        expected=[[t,'incoming' if s[0]!=d[0] else 'outgoing'] for t,s in texts.items()]
        must(sorted(m[:2] for m in state['messages'])==sorted(expected),'reopened history')
        for eid in state['received']:
            must(eid not in received,'duplicate receipt')
            received[eid]=d
        must({i for i,v in sent.items() if v==d}==set(state['sent']),'sent ids')
    must(set(sent)==set(received) and len(sent)==672,'complete inventory')
    for t in events('dispatch'):
        must(Counter(received[i] for i in t['ids'])==Counter({x:len(t['texts']) for x in roles-{t['actor']}}),'targets')
    for eid,d in sent.items():
        dest,storage,delivery=states_end[d]['sent'][eid]
        must(dest==keys[received[eid]] and storage=='replicated' and delivery=='delivered','delivery')
    phase='restore-'+target
    restored=states(target,phase)
    must(restored[0]['messages']==states(target,'baseline')[-1]['messages'],'old state')
    expected=read('expected-'+target)
    must(set(restored[-1]['received'])-set(restored[0]['received'])==set(expected['pending'])
         and len(expected['pending'])==220,'catchup')
    must(all(s['messages']==restored[1]['messages'] and s['received']==restored[1]['received']
             for s in restored[1:]),'changed on refetch')
    stats=[s['sync'] for s in restored if 'sync' in s]
    remaining=220
    for i,s in enumerate(stats):
        must(s['Pulled']==remaining and s['Imported']==(0 if i else 220) and
             s['Duplicates']==(remaining if i else 0) and (s['Acknowledged']>0 or not remaining),'receipt progress')
        remaining-=s['Acknowledged']
    must(remaining==stats[-1]['Pulled']==0,'empty pull')
    # Anchor monotonic HTTP response events to host guard readings. Pair
    # per actor in commit order and verify every signed body at that time.
    offsets=[round(dt.datetime.fromisoformat(x['data']['at']).timestamp()*1000-x['mono']/1e6)
             for x in rows if x['role']=='guard' and 'at' in x['data']]
    must(len(offsets)>=3 and max(offsets)-min(offsets)<1000,'clock discontinuity')
    times=defaultdict(list)
    for x in rows:
        data=x['data']
        if data.get('http','').endswith('/results'):
            key=keys[x['role']]
            must(data['http']=='/v2/mailbox/'+key+'/results' and data['status']==200,'HTTP result')
            times[key].append(round(x['mono']/1e6)+offsets[0])
    native=ev.NativeVerifier(library)
    relay=read('relay')
    prior=None
    replicas={}
    for path in (folder/'private').rglob('*.sqlite3'):
        inv=ev.collect('server',path,path.stem,folder.name,'NET-01')
        must(inv['scope']['cluster_id']==relay['config']['cluster_id'] and inv['scope']['node_id']==path.stem,'cluster')
        table={}
        for record in inv['records']:
            b,r=record['binding'],record['result']
            eid=b['envelope_id']
            must(eid not in table and record['terminal'] and int(r['received_at'])<int(b['not_after'])
                 and b['recipient_key_id']==keys[received[eid]] and b['sender_key_id']==keys[sent[eid]],'binding')
            must(native.call(op='verify_result',contact=record['contact'],binding=b,result=r)['outcome']=='delivered','signature')
            table[eid]=(b,r,record['contact'])
        must(set(table)==set(sent),'mailbox set')
        inputs=[json.dumps(relay)]
        clocks={k:deque(v) for k,v in times.items()}
        _,conn=ev.db_read(path)
        with closing(conn):
            must(conn.execute('pragma quick_check').fetchone()[0]=='ok','database')
            seen=set()
            for value,terminal in conn.execute("select value,terminal from ha_objects where kind='recipient_result'"):
                g=ev.loads(value)
                eid=g['result']['envelope_id']
                must(terminal and eid not in seen and table[eid][1:]==(g['result'],g['recipient_contact']),'detached receipt')
                seen.add(eid)
            must(seen==set(sent),'detached set')
            seen=set()
            for index,value in conn.execute('select commit_index,bytes from ha_applied join ha_payloads using(payload_hash) order by commit_index'):
                payload=ev.loads(value)
                auth=ev.loads(payload['authorization'])
                if auth['request_kind']!='record_result':continue
                body=ev.loads(payload['request_body'])
                eid=body['result']['envelope_id']
                must(eid not in seen and table[eid][1:]==(body['result'],body['recipient_contact']) and
                     auth['actor_id']==keys[received[eid]] and auth['operation_id']==payload['operation_id'],'request')
                seen.add(eid)
                inputs.append(json.dumps([clocks[auth['actor_id']].popleft(),payload['authorization'],payload['request_body']]))
            must(seen==set(sent) and not any(clocks.values()),'committed operations')
        verified,skew=map(int,subprocess.run([str(checker)],input='\n'.join(inputs)+'\n',encoding='utf8',
            stdout=subprocess.PIPE,check=True,timeout=90).stdout.split())
        must(verified==len(sent) and int(inv['scope']['applied_index'])==index,'head')
        snapshot=(index,table,inputs)
        must(prior is None or snapshot==prior,'replica disagreement')
        prior=snapshot
        replicas[path.stem]=dict(sha=inv['source_sha256'],verified=verified,head=index,max_delta_ms=skew)
    must(set(replicas)=={'S1','S2'},'both replicas')
    return dict(live_guard_audit_passed=False,archived_requests_verified=True,replicas=replicas,
        trace=ev.sha(folder/'trace.jsonl'),texts=len(texts),deliveries=len(sent),offline_ms=(end-start)//10**6,
        receipt_batches=[x['Acknowledged'] for x in stats],first_pages=[x['page_count'] for x in events(target,phase)
        if 'page_count' in x][:5],recovered=220,clock_range_ms=max(offsets)-min(offsets))


if __name__=='__main__':
    folder,library,checker=map(Path,sys.argv[1:])
    report=archived(folder,library,checker)
    ev.write_new(folder/'archive-check.json',report)
    print(json.dumps(report))
