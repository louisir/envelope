"""Offline proof checker for one four-device NET-01 instance."""
import hashlib
import sys
from contextlib import closing
from pathlib import Path

from four import LABELS, children, normalized
from verify import only, require, ev, check_delivery


def check_concurrent(folder,trace,expected):
    lines=(folder/'relay.log').read_text(encoding='utf8').splitlines()
    marker='NET01_RESULT '
    spans=[ev.loads(line.split(marker,1)[1]) for line in lines if marker in line]
    require(len(spans)==len(expected)>=2 and {s['path'] for s in spans}==set(expected),
            'missing or repeated result request')
    require(all(s['joined'] is True and s['status']==200 and
                0<=s['arrived_us']<=s['begin_us']<s['end_us'] for s in spans),
            'result request failed or synchronization timed out')
    overlap=min(s['end_us'] for s in spans)-max(s['begin_us'] for s in spans)
    require(overlap>0,'result handlers did not overlap')
    http=[(e['role'],e['data']) for e in trace if 'http' in e['data']]
    require(all(r['status']<500 for _,r in http),'server error during concurrent batch')
    receipts=[(r['http'],actor,r['status']) for actor,r in http if r['http'].endswith('/results')]
    require(sorted(receipts)==sorted((path,actor,200) for path,actor in expected.items()),
            'client and relay result requests differ')
    return dict(overlap_us=overlap,requests=spans,log_sha256=ev.sha(folder/'relay.log'))


def inspect(folder,library):
    plan=ev.read(folder/'candidate.json')
    local=plan['vm_run'] is None
    intent=ev.read(folder/'intent.json')
    src,primary,targets=intent['source'],intent['primary'],intent['targets']
    case=only(plan['cases'])
    direction=plan['direction']
    require(src=='V-'+direction[0] and primary=='U-'+direction[-1] and intent['direction']==direction
            and intent['case']==case and intent['real_devices']==(not local)
            and sorted([src]+targets)==sorted(LABELS),'inventory')
    retired=ev.read(folder/'retired.json')
    require(retired['complete'] and plan['worker']['envelope_ffi.dll']==ev.sha(library),'shutdown or FFI')
    if not local:
        require(retired['vm'] and set(retired['phones'])=={'U-A','V-A'} and plan['apk']
                and ev.read(folder/'vm-hashes.json')==plan['worker'],'four endpoints')
    trace=[ev.loads(line) for line in (folder/'trace.jsonl').read_text(encoding='utf8').splitlines()]
    require(all('error' not in e['data'] and e['data'].get('exit',0)==0 for e in trace),'worker failure')
    def rows(actor,k):
        return [e['data'] for e in trace if e['role']==actor and k in e['data']]
    def one(actor,k):
        return only(rows(actor,k))[k]
    if not local:
        require(one('preflight','vm_tcp'),'VM TCP')
    require(one('host','exit')==0,'host')
    native=ev.NativeVerifier(library)
    public=intent['public']
    keys={d:public[d]['device']['key_id'] for d in LABELS}
    require(len(set(keys.values()))==4 and len({public[d]['owner'] for d in LABELS})==2,'device keys')
    frozen=only(rows(src,'frozen'))
    bindings=[normalized(v) for v in frozen['frozen']]
    logical=frozen['logical']
    token=hashlib.sha256(logical.encode()).hexdigest()
    require(logical.startswith(public[src]['owner']+':') and len(bindings)==3 and
            len({b['envelope_id'] for b in bindings})==len({b['envelope_sha256'] for b in bindings})==3
            and all(b['sender_key_id']==keys[src] for b in bindings),'independent envelopes')
    index={v['recipient_key_id']:v for v in bindings}
    require(set(index)=={keys[d] for d in targets},'unexpected target')
    for d in LABELS:
        record=public[d]
        member=only(rows(d,'key'))
        require(member['label']==d and member['key']==keys[d] and member['empty']
                and record['owner']==public[d[0]+'-W']['owner']
                and record['other']==public['U-W' if d[0]=='V' else 'V-W']['owner']
                and record['roster']['root_contact']['key_id']==record['owner']
                and {c['device_id']:c['device_contact'] for c in record['roster']['devices']}==
                    {label:public[label]['device'] for label in LABELS if label[0]==d[0]},'membership')
        final=one(d,'multi')
        require(final==one(d+'-check','multi') and final['count']==1 and final['logical']==logical
                and final['body']==intent['body'] and final['self']==keys[d] and final['account']==record['owner']
                and final['peer']==record['other'] and final['direction']==('outgoing' if d[0]=='V' else 'incoming'),
                'reopen '+d)
    sender=one(src,'multi')
    data=children(sender)
    require(sender['display'].lower() in ('sent','delivered'),'sender terminal')
    rounds=[e['sentState'] for e in rows(src,'sentState')]
    require(len(rounds)==(2 if case=='recovery' else 1),'dispatch rounds')
    http=rows(src,'http')
    blocked=rows(src,'blocked')
    require(bool(blocked)==(case=='recovery') and all(e['target']==keys[primary] and
            e['blocked']=='/v2/envelopes' for e in blocked),'fault scope')
    if case=='recovery':
        require(rounds[0]==one(src,'prior'),'restart before recovery')
    wire=rows('wire','via')
    require(all(e['hash']==index[keys[primary]]['envelope_sha256'] for e in wire),'payload changed')
    confirmed={'direct':[('direct','returned')],'route':[('direct','failed'),('route','returned')],
               'ackloss':[('direct','ack_lost'),('route','failed')],
               'mailbox':[('direct','failed'),('route','failed')]}
    route=[(e['via'],e['result']) for e in wire]
    if case=='recovery':
        require(route[:2]==confirmed['mailbox'] and all(e==('route','failed') for e in route[2:]),'retry wire')
    else:
        require(route==confirmed[case],'wrong route')
    acks=rows('ack','recipient_result')
    require(len(acks)==int(case in ('direct','route','ackloss')),'ACK inventory')
    sent=dict(source=src,platform=src[-1],logical_id=token,body_sha256=intent['body'],targets=[])
    received=[]
    mailbox={}
    for d in targets:
        key=keys[d]
        b=index[key]
        eid=b['envelope_id']
        role='mirror' if d[0]==src[0] else 'peer'
        sent['targets'].append(dict(device=d,platform=d[-1],role=role,envelope_id=eid))
        row=data[key]
        target=one(d,'multi')
        receipt=ev.loads(row['result'])
        proof=native.call(op='verify_result',contact=public[d]['device'],binding=b,result=receipt)
        require(proof['outcome']=='delivered' and int(proof['received_at'])<int(b['not_after'])
                and row['delivery'].lower()=='delivered' and normalized(row['binding'])==b
                and row['logical']==logical and not target['children'] and ev.loads(only(target['acks']))==receipt,
                'recipient signature '+d)
        if d==primary and acks:
            require(only(acks)['recipient_result']==receipt and only(acks)['envelope_id']==eid,'inconsistent ACK')
        android=not local and d.endswith('-A')
        image=only(rows(d+('-check' if android else '-render'),'offscreen'))
        require(image['total']==image['offscreen']==1 and image['id']==(logical if android else eid)
                and image['body']==intent['body'],'render '+d)
        if android:
            require(len(image['rgba_sha256'])==64 and image['frames']>0 and any(
                v['view']=='resumed' and v['messages']==v['visible']==v['text']==1 for v in rows(d+'-check','view')),
                'Android surface')
        tcp=d==primary and case in ('direct','route')
        for i,state in enumerate(rounds):
            prior=children(state)[key]
            require(normalized(prior['binding'])==b and prior['logical']==logical,'changed child')
            pending=case=='recovery' and d==primary and i==0
            require(prior['storage'].lower().replace('_','')==('localpending' if tcp or pending else 'replicated')
                    and prior['delivery'].lower()==('delivered' if tcp else 'pending')
                    and (ev.loads(prior['result'])==receipt if tcp else prior['retained'] and not prior['result']),
                    'premature success '+d)
        stores=[v for v in http if v['target']==key and v['http']=='/v2/envelopes' and v['status']==200]
        queries=[v for v in http if v['target']==key and v['http']=='/v2/routes/lookup' and v['status']==200]
        require(len(stores)==int(not tcp) and bool(queries)==(d!=primary or case!='direct'),'directory or submit '+d)
        attempts=[]
        def attempt(via,result):
            attempts.append(dict(envelope_id=eid,via=via,result=result))
        if d==primary:
            for i,(via,outcome) in enumerate(route):
                attempt(via,'confirmed' if outcome=='returned' else outcome)
                if i==1 and case=='recovery':
                    for _ in blocked:attempt('mailbox','failed')
        pulls=rows(d,'pulled')
        require(len(pulls)==int(not tcp),'unexpected pull')
        if not tcp:
            stats={k.lower():v for k,v in only(pulls)['pulled'].items()}
            duplicate=case=='ackloss' and d==primary
            require(stats['pulled']==stats.get('acked',stats.get('acknowledged'))==1
                    and stats['duplicates']==int(duplicate) and stats['imported']==int(not duplicate)
                    and not stats['quarantined'],'mailbox counts '+d)
            attempt('mailbox','confirmed')
            mailbox[eid]=(b,receipt)
        received.append(dict(device=d,logical_id=token,envelope_id=eid,body_sha256=intent['body'],
            verified=True,reopened=True,ack_verified=True,stored=1,displayed=1,false_success=False,
            pending_after_restart=case=='recovery' and d==primary,attempts=attempts))
    audit=ev.read(folder/'audit.json')
    require(audit['verified'] and audit['result_guards_verified']==len(mailbox)
            and set(audit['ids'])==set(mailbox) and audit==ev.read(folder/'host-inventory.json'),'audit')
    checks={}
    for path in (folder/'private').rglob('*.sqlite3'):
        _,db=ev.db_read(path)
        with closing(db):
            require(db.execute('pragma quick_check').fetchone()[0]=='ok','sqlite')
        node=path.stem
        result=ev.collect('server',path,node,folder.name,'NET-01')
        scope=result['scope']
        require(node not in checks and scope['node_id']==node and int(scope['applied_index'])==audit['head']
                and scope['cluster_id']==ev.read(folder/'relay.json')['config']['cluster_id'],'scope')
        records=result['records']
        require(len(records)==len(mailbox) and all(r['terminal'] for r in records) and
            {r['binding']['envelope_id']:(r['binding'],r['result']) for r in records}==mailbox,'replicas')
        checks[node]=dict(sha256=result['source_sha256'],delivered=len(records),head=audit['head'])
    require(set(checks)=={'S1','S2'},'two nodes')
    instance='NET-01_'+direction+'_multi_'+case
    result=dict(instance_id=instance,sent=[sent],received=received,real_devices=not local,
                replicas=checks,formal_case_passed=False,trace_sha256=ev.sha(folder/'trace.jsonl'))
    if plan.get('concurrent_receipts'):
        expected={f'/v2/mailbox/{keys[d]}/results':d for d in targets
                  if d!=primary or case not in ('direct','route')}
        result['concurrent_receipts']=check_concurrent(folder,trace,expected)
    check_delivery(instance,result)
    return result


if __name__=='__main__':
    folder,library=map(Path,sys.argv[1:3])
    proof=inspect(folder,library)
    ev.write_new(folder/'verified.json',proof)
    print(proof['instance_id'],'verified',len(proof['received']),'real',proof['real_devices'])
