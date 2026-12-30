"""Read-only D5 reconciliation. Full restoration and MD-31 are separate gates."""
import base64
import hashlib
import json
import re
import sys
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'groups/check'))
import verify


def files_check(folder,keys,trace,turns,table,replicas,must):
    real=verify.ev.read(folder/'devices.json')['real']
    plan=verify.ev.read(folder/'plan.json')
    paths=[('U-W','U-A'),('V-W','V-A'),('U-A','V-W'),('V-A','U-W')]
    must([(p['sender'],p['target']) for p in plan]==paths,'plan')
    must([t['action'] for t in turns]==['send5']*4+['create']+['accept']*3+['text'],'turns')
    gid=turns[-1]['id']
    must(all(t['id']==gid for t in turns[4:]),'group fixture')
    pending=None
    calls=[]
    current={}
    ready={}
    for e in trace:
        d,r=e['role'],e['data']
        if d=='command':
            must(pending is None and not r['negative'],'command')
            pending=r
            if r['op'] in ('create','accept','pull','text'):current.pop(r['actor'],None)
        if d in keys and 'ready' in r:
            must(r['ready']==keys[d],'vault')
            ready[d]=ready.get(d,0)+1
        if d in keys and 'reply' in r:
            q,p=pending,r['reply']
            must(q and q['actor']==d and 'denied' not in p,'response')
            if q['op'].endswith('5'):
                must(p['key']==keys[d],'identity')
                if q['op']=='open5' and p['outcome']!='accepted' and (real or d in current):
                    must(current[d]==p['rows'],'unexpected mutation')
                calls.append((q,p))
                current[d]=p['rows']
            pending=None
    must(not pending,'pending')
    digest=set()
    def source_rows(op):
        return [(q,p) for q,p in calls if q['op']==op]
    def check_hash(job,q,p,field,receiver,ids):
        seed=job[field]
        raw=bytes((i*73+ord(seed[i%32]))%256 for i in range(8192))
        h=hashlib.sha256(raw).hexdigest()
        must(q['actor']==job['sender'] and q['to']==[keys[job['target']]] and
             q['seed']==seed and h==p['source'] and h not in digest,'source')
        digest.add(h)
        # Online assembly can finish on either the manifest or the chunk.
        rows=[r for r in receiver if r['id'] in ids]
        must(len(rows)==1 and rows[0]==dict(id=rows[0]['id'],peer=keys[job['sender']],
             direction='incoming',bytes=8192,hash=h),'receiver file')
    online=source_rows('send5')
    offline=source_rows('seal5')
    opens=source_rows('open5')
    must(len(online)==len(offline)==4 and len(opens)==16,'file count')
    for i,job in enumerate(plan):
        x,y,z=job['sender'],job['target'],job['wrong']
        must(z in keys and z not in [x,y],'wrong recipient fixture')
        q,p=online[i]
        t=turns[i]
        must(t['actor']==x and t['targets']==[y] and t['id']==p['id'] and
             t['id'] in t['ids'] and len(t['ids'])==2 and not t['direct'],'file receipts')
        check_hash(job,q,p,'online',current[y],t['ids'])
        q,p=offline[i]
        check_hash(job,q,p,'offline',current[y],[p['id']])
        wire=base64.b64decode(p['wire'],validate=True)
        must(p['id'] not in table,'offline mailbox')
        for j,(request,response) in enumerate(opens[i*4:i*4+4]):
            must(request['actor']==(z if j==0 else y),'recipient')
            body=base64.b64decode(request['wire'],validate=True)
            must(len(body)==len(wire) and sum(a!=b for a,b in zip(body,wire))==int(j==1),'wire')
            phone=real and request['actor'].endswith('-A')
            expected=['rejected','rejected','accepted','duplicate' if phone else 'rejected'][j]
            must(response['outcome']==expected,'import')
            if phone:must(response['fileDelta']==int(j==2),'orphan')
            if j==2:must(response['id']==p['id'] and
                         sum(row['id']==p['id'] for row in response['rows'])==1,'import id')
            if j==3 and not phone:must(response['exception']=='CryptographicException','replay')
    profiles={}
    unexpected_chat_events=[]
    for d in keys:
        snapshots=[p for q,p in source_rows('rows5') if q['actor']==d]
        must(ready[d]>=3 and snapshots[-2]['seq']==0 and
             all(p['rows']==current[d] for p in snapshots[-3:]),'reopen')
        (backup,)=[p for q,p in source_rows('backup5') if q['actor']==d]
        before=backup['before']
        history=next(e['data']['reply']['group']['events'] for e in reversed(trace)
                     if e['role']==d and 'group' in e['data'].get('reply',{}))
        must(sorted(e[1] for e in history)==sorted(['group_invite','group_message']+['member_accepted']*3),'fixture')
        controls={eid for eid,kind,_ in history if kind!='group_message'}
        ids=set(before['events'])
        must(len(ids)==len(before['events']) and controls<=ids<={e[0] for e in history},'group history')
        if ids!=controls:unexpected_chat_events.append(d)
        must(before==backup['after'] and backup['recovered']==keys[d] and
             sorted(before['contacts'])==sorted(v for k,v in keys.items() if k!=d) and
             before['groups']==[gid] and len(controls)==4,'directory')
        must(set(backup['denials'])=={'wrong','corrupt'} and re.fullmatch('[0-9a-f]{64}',backup['encrypted']),'backup')
        flags=backup['contents']
        must(flags['messages'] is False and flags['file_cache'] is False and
             backup['rows']==current[d] and backup['restoredRows']==[],'backup exclusions')
        incoming=[r for r in current[d] if r['direction']=='incoming' and 'hash' in r]
        must(len(incoming)==2 and len({r['id'] for r in current[d]})==len(current[d]),'duplicate')
        profiles[d]=dict(rows=len(current[d]),attachments=sum('hash' in r for r in current[d]),
                         restored_rows=0,restored_attachments=0,contacts=3,group=gid,events=before['events'])
    return dict(real=real,verified_receipts=len(table),replicas=replicas,online=4,offline=4,
                wrong_recipient=4,tamper=4,replay=4,identity=4,invalid_backups=8,profiles=profiles,
                unexpected_chat_events=unexpected_chat_events,portable_scope_ok=not unexpected_chat_events,
                full_recovery=False,formal_case_passed=False)


if __name__=='__main__':
    report=verify.check(Path(sys.argv[1]),Path(sys.argv[2]),files_check)
    print(json.dumps(report,indent=2))
    if not report['portable_scope_ok']:sys.exit('backup retained chat events')
