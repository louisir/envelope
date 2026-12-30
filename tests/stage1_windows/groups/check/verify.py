"""Recheck a retired D2 group run, both SQLite replicas and device evidence."""
from contextlib import closing
from pathlib import Path
from collections import Counter
import sys
import json
sys.path.insert(0,str(Path(__file__).resolve().parents[4]))
from scripts import acceptance_evidence as ev


def check(folder, library, files_check=None):
    def read(name):
        return ev.read(folder/(name+'.json'))
    def must(ok,what):
        if not ok:raise ValueError(what)
    candidate=read('candidate')
    devices=read('devices')
    keys=devices['keys']
    frozen=candidate['frozen']
    must(len(set(keys.values()))==4 and not candidate['probe'],'fresh identities')
    must(frozen['files']['envelope_ffi.dll']==ev.sha(library),'FFI')
    retired=read('retired')
    if candidate['vm']:
        must(devices['real'] and retired['vm'] and set(retired['phones'])=={'U-A','V-A'}
             and read('vm-hashes')==frozen['files'] and frozen==ev.read(folder.parent/'freeze.json'),'inventory')
    trace=[ev.loads(line) for line in (folder/'trace.jsonl').read_text(encoding='utf8').splitlines()]
    must(not any('error' in e['data'] or e['data'].get('exit',0)!=0 for e in trace),'workers')
    if candidate['vm']:
        must(any(e['role']=='preflight' and e['data'].get('vm_tcp') for e in trace),'VM connection')
    turns=[e['data'] for e in trace if e['role']=='turn']
    byid={eid:t for t in turns for eid in t['ids']}
    direct={eid for t in turns for eid in t.get('direct',[])}
    mailbox=set(byid)-direct
    audit=read('audit')
    must(audit['verified'] and set(audit['ids'])==mailbox and direct<=set(byid) and
         set(audit.get('direct_ids',[]))==direct and len(byid)==audit['result_guards_verified'] and
         len(byid)==sum(len(t['ids']) for t in turns),'relay inventory')
    native=ev.NativeVerifier(library)
    replicas={}
    table={}
    for db in (folder/'private').rglob('*.sqlite3'):
        _,conn=ev.db_read(db)
        with closing(conn):
            must(conn.execute('pragma quick_check').fetchone()[0]=='ok','sqlite')
        inventory=ev.collect('server',db,db.stem,folder.name,'NET-01')
        scope=inventory['scope']
        must(scope['node_id']==db.stem and db.stem not in replicas and
             scope['cluster_id']==read('relay')['config']['cluster_id'] and
             int(scope['applied_index'])==audit['head'],'replication')
        local={}
        for row in inventory['records']:
            b,r=row['binding'],row['result']
            eid=b['envelope_id']
            turn=byid[eid]
            must(row['terminal'] and b['sender_key_id']==keys[turn['actor']] and eid not in local,'sender')
            target=next(k for k,v in keys.items() if v==b['recipient_key_id'])
            must(target in turn['targets'] and int(r['received_at'])<int(b['not_after']),'recipient')
            proof=native.call(op='verify_result',contact=row['contact'],binding=b,result=r)
            must(proof['outcome']=='delivered','signature')
            local[eid]=(target,b,r)
        must(set(local)==mailbox and (not table or table==local),'replicas')
        table=local
        replicas[db.stem]=inventory['source_sha256']
    must(set(replicas)=={'S1','S2'},'two replicas')
    for d in keys:
        contact=next(json.loads(e['data']['contact']) for e in trace if e['role']==d and 'contact' in e['data'])
        must(contact['key_id']==keys[d],'device identity')
        last=next(e['data']['reply'] for e in reversed(trace) if e['role']==d and 'reply' in e['data'])
        for child in last.get('direct',[]):
            raw=child['binding']
            b={k:raw[k] if k in raw else raw[''.join(p.capitalize() for p in k.split('_'))]
               for k in ('sender_key_id','recipient_key_id','operation_id','envelope_id','envelope_sha256','not_after')}
            eid=b['envelope_id']
            r=json.loads(child['result'])
            must(eid in direct and eid not in table and keys[d]==b['sender_key_id'] and d==byid[eid]['actor'],'direct sender')
            target=next(t for t in keys if keys[t]==b['recipient_key_id'])
            peer=next(json.loads(e['data']['contact']) for e in trace if e['role']==target and 'contact' in e['data'])
            must(int(r['received_at'])<int(b['not_after']) and
                 native.call(op='verify_result',contact=peer,binding=b,result=r)['outcome']=='delivered','direct receipt')
            table[eid]=(target,b,r)
    must(set(table)==set(byid),'signed receipt coverage')
    # A direct send has no mailbox row. Both replicas must still contain
    # exactly one terminal guard for it, bound to the same signed receipt.
    for db in (folder/'private').rglob('*.sqlite3'):
        _,conn=ev.db_read(db)
        seen=set()
        with closing(conn):
            for value,terminal in conn.execute("SELECT value,terminal FROM ha_objects WHERE kind='recipient_result'"):
                guard=ev.loads(value)
                result=guard['result']
                eid=result['envelope_id']
                must(terminal and eid in table and eid not in seen,'guard identity')
                target,b,r=table[eid]
                must(result==r and guard['recipient_contact']['key_id']==keys[target],'guard binding')
                must(native.call(op='verify_result',contact=guard['recipient_contact'],binding=b,
                                 result=result)['outcome']=='delivered','guard signature')
                seen.add(eid)
        must(seen==set(byid),'replica guard coverage')
    for turn in turns:
        actual=Counter(table[eid][0] for eid in turn['ids'])
        must(actual==Counter(turn['targets']*(2 if turn['action'] in ('file','send5') else 1)),'target set')
    replies={d:[e['data']['reply'] for e in trace if e['role']==d and 'reply' in e['data']] for d in keys}
    final={d:rr[-1] for d,rr in replies.items()}
    a,b,c,d=candidate['roles']
    lifecycle=candidate['policy']=='lifecycle'
    for actor,row in final.items():
        must(sorted(row['received'])==sorted(eid for eid,v in table.items() if v[0]==actor),'receipt set')
        must(set(row['sent'])=={eid for eid,t in byid.items() if t['actor']==actor},'outbox')
        must(all(v[2]=='delivered' for v in row['sent'].values()),'not delivered')
        if files_check:continue
        if lifecycle:
            must(len([r for r in replies[actor] if r['seq']==0])==2,'reopen')
            continue
        must(row['group']['members'][keys[d]][0]=='removed','removed')
        if actor!=d:must(not row['group']['active'],'dissolved')
        must(len([r for r in replies[actor] if r['seq']==0])==3,'reopened')
    if files_check:
        return files_check(folder,keys,trace,turns,table,replicas,must)
    messages=[e['data'] for e in trace if e['role']=='command' and e['data']['op']=='text' and not e['data']['negative']]
    text_turns=[t for t in turns if t['action']=='text']
    if lifecycle:
        must(not messages and len(turns)==21,'lifecycle inventory')
        created=[t for t in turns if t['action']=='create']
        must(len(created)==6 and len({t['id'] for t in created})==6,'groups')
        seen=set()
        for t in created:
            gid=t['id']
            states={k:next(r['group'] for r in reversed(rr) if r.get('group',{}).get('id')==gid) for k,rr in replies.items()}
            policy=states[a]['policy']
            if states[a]['active']:
                must(all(states[k]['name']=='renamed-'+policy and states[k]['avatar']=='avatar-'+policy
                    and states[k]['active'] for k in (a,b,c)),'metadata')
                must(all(r['members'][keys[d]][0]=='left' for r in states.values()),'decline')
            else:
                must(all(not r['active'] and r['members'][keys[a]][0]=='left' for r in states.values()),'owner dissolution')
            seen.add((policy,states[a]['active']))
        must(seen=={(p,v) for p in ('normal','verified','consensus') for v in (False,True)},'policies')
    else:
        must(len(messages)==len(text_turns)==5 and {t['actor'] for t in text_turns}==set(keys),'rotation')
        policy=candidate['policy']
        must(policy in ('normal','verified','consensus'),'policy')
        expected=['create','accept','accept','invite','accept']
        if policy=='consensus':
            expected.append('endorse')
        must([t['action'] for t in turns]==expected+['text']*4+['remove','text','leave'],'sequence')
        must([t['actor'] for t in turns[:5]]==[a,b,c,a,d],'invite order')
        if policy=='consensus':
            must(turns[5]['actor']==b,'second endorser')
        for actor,rows in replies.items():
            states=[r['group'] for r in rows if r.get('group')]
            must(all(g['policy']==policy and g['id']==turns[0]['id'] for g in states),'group')
            if actor!=d:
                must(any(g['epoch']==3 and set(g['members'])=={keys[a],keys[b],keys[c]}
                         and all(m[0]=='active' for m in g['members'].values()) for g in states),'initial admission')
            if policy=='consensus':
                for epoch,status in [(5,'accepted'),(6,'active')]:
                    must(any(g['epoch']==epoch and g['members'][keys[d]][0]==status
                             and all(g['members'][keys[k]][0]=='active' for k in (a,b,c))
                             for g in states),'consensus threshold')
        # Derive recipients independently of the controller's claimed targets.
        for index,t in enumerate(text_turns):
            sender=t['actor']
            active=[a,b,c,d] if index<4 else [a,b,c]
            expected=set(active)-{sender}
            if policy=='verified':
                expected={dict([(a,b),(b,a),(c,d),(d,c)])[sender]}
            must(set(t['targets'])==expected and sender==[a,b,c,d,a][index],'text routing')
    for msg,t in zip(messages,text_turns):
        for target,row in final.items():
            matched=[v for v in row['group']['texts'] if v[0]==msg['text']]
            must(len(matched)==int(target==t['actor'] or target in t['targets']),'message count')
            if target in t['targets']:
                must(matched[0][1]=='incoming' and matched[0][2] in t['ids'],'message binding')
    must(sum(1 for rr in replies.values() for r in rr if 'denied' in r)==sum(1 for e in trace
        if e['role']=='command' and e['data']['negative']),'negative cases')
    return dict(real=devices['real'],policy=candidate['policy'],owner=a,replicas=replicas,turns=len(turns),direct=len(direct),
        verified=len(table),texts=len(messages),text_deliveries=sum(len(t['targets']) for t in text_turns),
        refused=sum(1 for rr in replies.values() for r in rr if 'denied' in r),
        statuses=dict(Counter(e['data']['status'] for e in trace if 'http' in e['data'])),
        trace=ev.sha(folder/'trace.jsonl'),end=retired['at'])

if __name__=='__main__':
    folder,library=map(Path,sys.argv[1:])
    proof=check(folder,library)
    ev.write_new(folder/'verified.json',proof)
    print(json.dumps(proof,ensure_ascii=False))
