"""Verify only this production QA run. Keep unrelated traffic out of reports."""
from pathlib import Path
from contextlib import closing
import json,sys,subprocess,sqlite3,hashlib
from collections import Counter
sys.path.insert(0,str(Path(__file__).resolve().parents[3]))
from scripts import acceptance_evidence as ev
out,secret,library,recovery,trust=map(Path,sys.argv[1:])
def need(ok,what):
    if not ok:raise ValueError(what)
trace=[ev.loads(line) for line in (out/'trace.jsonl').read_text('utf8').splitlines()]
read=lambda p:json.loads(p.read_bytes())
def verify_replicas(sent,claims,nodes,prefix):
    verifier=ev.NativeVerifier(library)
    replicas={}
    baseline=None
    for n in nodes:
        snap=secret/(prefix+n)
        v=json.loads(subprocess.check_output([str(recovery),'verify','--snapshot-dir',str(snap),'--administrator-public',read(trust)['admin_public']]))['contents']
        need(v['identity']['node_id']==n and v['applied_index']>291,'replica')
        with closing(sqlite3.connect((snap/'snapshot.sqlite3').resolve().as_uri()+'?mode=ro&immutable=1',uri=True)) as db:
            need(db.execute('pragma quick_check').fetchone()[0]=='ok','sqlite check')
            def subset(kind,field):
                sql="select terminal,value from ha_objects where kind=? and json_extract(cast(value as text),?) in ("+','.join('?' for _ in sent)+")"
                return [(term,ev.loads(data)) for term,data in db.execute(sql,[kind,field,*sent])]
            guards={r['result']['envelope_id']:r for _,r in subset('recipient_result','$.result.envelope_id')}
            rows={}
            for terminal,mail in subset('mailbox','$.binding.envelope_id'):
                b=ev.binding(mail['binding'])
                i=b['envelope_id']
                r=guards[i]['result']
                need(terminal and i not in rows and b['sender_key_id']==claims[i] and b['recipient_key_id']==sent[i],'binding')
                need(int(r['received_at'])<int(b['not_after']) and guards[i]['recipient_contact']['key_id']==sent[i],'timestamp')
                need(verifier.call(op='verify_result',contact=guards[i]['recipient_contact'],binding=b,result=r)['outcome']=='delivered','signature')
                rows[i]=(b,r)
            need(set(rows)==set(sent) and (baseline is None or baseline==rows),'replica results')
            baseline=rows
            original=secret/('frozen-'+n)
            old=json.loads(subprocess.check_output([str(recovery),'verify','--snapshot-dir',str(original),'--administrator-public',read(trust)['admin_public']]))['contents']
            need(old['identity']==v['identity'],'incarnation')
            with closing(sqlite3.connect((original/'snapshot.sqlite3').resolve().as_uri()+'?mode=ro&immutable=1',uri=True)) as src:
                seen=0
                for key,raw in src.execute("select object_key,value from ha_objects where kind='recipient_result'"):
                    need(db.execute("select value from ha_objects where kind='recipient_result' and object_key=?",(key,)).fetchone()==(raw,),'old receipt')
                    seen+=1
                need(seen==38,'previous receipts')
            replicas[n]=dict(head=v['applied_index'],chain=v['applied_chain_sha256'],state=v['object_state_sha256'],signed=len(rows),retained=seen)
    need(len({(r['head'],r['chain'],r['state']) for r in replicas.values()})==1,'replica chain or state')
    return replicas

if not (out/'business.json').exists():
    sent={}
    claims={}
    received={}
    current={}
    for row in trace:
        r=row['data'].get('reply',{})
        if r.get('key'):current[row['role']]=r
    need(len(current)==4,'stores')
    for r in current.values():
        need(len(r['messages'])==5,'five messages')
        for i,k in r['sent'].items():
            need(i not in sent,'duplicate')
            claims[i]=r['key']
            sent[i]=k[0]
        for i in r['received']:
            need(i not in received,'duplicate')
            received[i]=r['key']
    need(len(sent)==15 and received==sent,'recipient set')
    proof=dict(interrupted=True,replicas=verify_replicas(sent,claims,['s1'],'post2-'),trace=ev.sha(out/'trace.jsonl'))
    ev.write_new(out/'interim.json',proof)
    print(json.dumps(proof))
    sys.exit(0)
need(read(out/'retired.json')['vm'] and read(out/'candidate.json')['frozen']==read(out.parent/'freeze.json'),'retired')
need(read(out/'vm-hashes.json')==read(out.parent/'freeze.json')['files'],'vm')
need(read(out/'business.json')['rows']==dict.fromkeys(['U-A','V-A','V-W','U-W'],6),'history')
started={}
final={}
claims={}
for e in trace:
    d=e['data']
    if 'live' in d:
        need(d['epoch']=='4','leader epoch')
        started[e['role']]=[d['live'],d['term']]
    if e['case']=='persist' and 'reply' in d:final[e['role']]=d['reply']
    if e['role']=='exchange':
        for i in d['ids']:claims[i]=d['source']
continuation=out/'continuation.json'
if continuation.exists():
    origin=read(continuation)
    original=out.parent/origin['original']
    need(original.parent==out.parent and ev.sha(original/'trace.jsonl')==origin['trace'],'original trace')
    need(read(original/'candidate.json')['frozen']==read(out/'candidate.json')['frozen'],'component change')
    need(read(original/'retired.json')['vm'] and len(claims)==6 and set(origin['offline']).issubset(claims),'interruption')
    previous=[ev.loads(line) for line in (original/'trace.jsonl').read_text('utf8').splitlines()]
    for e in previous:
        if e['role']=='exchange':
            for i in e['data']['ids']:
                need(i not in claims,'duplicate submission')
                claims[i]=e['data']['source']
    # Only the final reopened stores and signed server results establish delivery.
need(set(started)=={'U-A','V-A'} and len(final)==4,'clients')
need(len(claims)==18 and set(claims)==set(read(out/'business.json')['ids']),'envelopes')
sent={}
received={}
for device,row in final.items():
    need(len(row['messages'])==6 and len({r[0] for r in row['messages']})==6,'duplicates')
    for i,r in row['sent'].items():
        need(i not in sent and claims[i]==row['key'] and r[2].lower()=='delivered','terminal')
        sent[i]=r[0]
    for i in row['received']:
        need(i not in received,'duplicate device result')
        received[i]=row['key']
need(sent==received and set(sent)==set(claims),'inboxes')
replicas=verify_replicas(sent,claims,['s1','s2','s3'],'post-')
proof=dict(continuation=read(continuation)['original'] if continuation.exists() else None,phones=started,logical=6,deliveries=len(sent),replicas=replicas,persisted={k:len(x['messages']) for k,x in final.items()},trace=ev.sha(out/'trace.jsonl'))
ev.write_new(out/'verified.json',proof)
print(json.dumps(proof))
