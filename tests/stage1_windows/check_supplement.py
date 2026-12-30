"""Recheck the two live replica databases, device transcripts and carrier digests."""
from pathlib import Path
from collections import Counter
import hashlib
import json
import sys

M=Path(__file__).resolve().parent
sys.path.insert(0,str(M/'groups/check'))
import verify
from verify import ev

def review(folder,keys,trace,turns,table,replicas,must):
    must(ev.read(folder/'devices.json')['real'] and len(table)==8 and len(turns)==4,'four devices')
    for path,digest in ev.read(folder/'candidate.json')['frozen']['source'].items():
        must(ev.sha(M.parents[1]/path)==digest,'input '+path)
    pending=None
    events=[]
    codes=Counter()
    for entry in trace:
        role,r=entry['role'],entry['data']
        if role=='command':
            must(not pending and not r['negative'],'commands')
            pending=r
        if 'http' in r:codes[r['status']]+=1
        if role.startswith('replace-'):
            role=role[len('replace-'):]
            must(role in keys,'unexpected identity worker')
        if role in keys:
            if 'ready' in r and not entry['role'].startswith('replace-'):must(r['ready']==keys[role],'new session')
            if 'reply' in r:
                must(pending and pending['actor']==role and 'denied' not in r['reply'],'reply')
                events.append((pending,r['reply']))
                pending=None
    must(not pending and not any(k>=500 for k in codes),'pending or 5xx')
    def calls(op):return [(q,r) for q,r in events if q['op']==op]
    must(len(calls('send5'))==len(calls('rows5'))==4,'online count')
    receive={q['actor']:r['rows'] for q,r in calls('rows5')}
    hashes=set()
    for (q,r),turn in zip(calls('send5'),turns,strict=True):
        x,y=turn['actor'],turn['targets'][0]
        seed=q['seed']
        h=hashlib.sha256(bytes((i*73+ord(seed[i%32]))%256 for i in range(8192))).hexdigest()
        must(turn['action']=='send5' and q['actor']==x and q['to']==[keys[y]] and
             r['source']==h and h not in hashes,'online payload')
        hashes.add(h)
        rows=[row for row in receive[y] if row['id'] in turn['ids']]
        must(len(rows)==1 and rows[0]==dict(id=rows[0]['id'],peer=keys[x],bytes=8192,
             direction='incoming',hash=h),'online receipt')
    result=dict(folder=folder.name,replicas=replicas,trace=ev.sha(folder/'trace.jsonl'),
                ids=sorted(table),status=dict(codes),apk=ev.read(folder/'candidate.json')['frozen']['apk'])
    if calls('streamSeal'):
        must(len(calls('streamSeal'))==len(calls('streamOpen'))==2,'offline count')
        paths=[]
        for actor in ('U-A','V-A'):
            calls_http=[e['data'] for e in trace if e['role']==actor and 'http' in e['data']]
            idx=next(i for i,r in enumerate(calls_http) if r['http']=='/v2/routes/lookup')
            expected=[('/v2/routes/lookup',403),('/v2/devices/register',200),('/v2/routes/lookup',200),
                      ('/v2/envelopes',200),('/v2/envelopes',200)]
            missing=hashlib.sha256(b'{"code":"AUTH_FAILED","protocol_version":2,"reason":"NOT_REGISTERED"}').hexdigest()
            must([(v['http'],v['status']) for v in calls_http[idx:idx+5]]==expected and
                 calls_http[idx]['sha256'].lower()==missing,'initial registration and retry')
        for (q,s),(p,r) in zip(calls('streamSeal'),calls('streamOpen'),strict=True):
            x,y,n=q['actor'],p['actor'],q['mib']
            proof=ev.read(folder/(x+'-stream.json'))
            must(q['to']==[keys[y]] and p['mib']==n==proof['mib'] and n in (64,256,1024) and
                 proof['sender']==x and proof['target']==y and s==proof['seal'] and r==proof['opened'],'transcript')
            must(all(s[k]==r[k] for k in ('id','contentSha','wireSha','wireBytes','bytes')) and
                 s['bytes']==n*1024**2 and s['wireBytes']>s['bytes'] and s['contentSha']!=s['wireSha'] and
                 len(s['wireSha'])==len(s['contentSha'])==64,'offline hashes')
            for row in (s,r):
                must(row['elapsedMs']>0 and row['peakRss']>=row['startRss']>0,'resource metrics')
            phone=next(t for t in (x,y) if t.endswith('-A'))
            samples=[e['data'] for e in trace if e['role']=='usage' and e['data']['actor']==phone]
            must(len(samples)>=2 and min(t['margin'] for t in samples)>256*1024**2,'samples')
            paths.append(dict(proof,samples=len(samples),cpuSeconds=samples[-1]['cpuSeconds']-samples[0]['cpuSeconds'],
                              marginDelta=samples[0]['margin']-samples[-1]['margin']))
        must({p['sender'] for p in paths}|{p['target'] for p in paths}=={'U-W','U-A','V-A'},'offline devices')
        if any(p['mib']==1024 for p in paths):
            clock=folder/'guard-times.json'
            witnessed=ev.read(clock)
            config=ev.read(folder/'relay.json')['config']
            must(len(witnessed)==len(table) and all(int(config['issued_at'])<=t<int(config['not_after'])
                                                      for t in witnessed.values()),'long audit observation')
            result['clock']=ev.sha(clock)
            blocks=[e['data'] for e in trace if e['role']=='carrier']
            length=next(p['seal']['wireBytes'] for p in paths if p['sender']=='U-W')
            step=16*1024**2
            must(len(blocks)==(length+step-1)//step and
                 all(b['actor']=='V-A' and b['block']==i and b['end']==min(length,i*step) and
                     1<=b['attempts']<=3 and len(b['sha'])==64 for i,b in enumerate(blocks,1)),'carrier blocks')
            result['blocks']=len(blocks)
            result['rechecks']=sum(b['attempts']-1 for b in blocks)
        result['streams']=paths
    elif calls('replaceStage'):
        record=ev.read(folder/'replacement.json')
        must(record['old']==keys and set(record['new'])==set(keys) and
             len(set(keys.values())|set(record['new'].values()))==8,'replacement identities')
        must(len(set(record['staged'].values()))==4 and
             set(record['staged'].values()).isdisjoint(table),'pending inventory')
        for d in keys:
            steps=[(q,r) for q,r in events if q['actor']==d and q['op'].startswith('replace')]
            must([q['op'] for q,r in steps]==['replaceStage','replaceCancel','replaceConfirm','replaceRead'],'order')
            stage,cancel,confirmed,final=[r for q,r in steps]
            pending=record['staged'][d]
            old=stage['after']
            must(old['key']==keys[d] and old['contacts']==3 and pending==stage['staged'] and
                 pending in old['pending'] and pending in old['messages'] and
                 old==cancel['before']==cancel['after']==confirmed['before'],'cancel persisted')
            fresh=record['new'][d]
            clean=dict(key=fresh,contacts=0,messages=[],pending=[],rows=0,results=0)
            must(cancel['candidate']!=keys[d] and confirmed['candidate']==fresh and
                 confirmed['after']==final['before']==final['after']==clean,'cleanup persisted')
            ready=[e['data']['ready'] for e in trace if e['role']=='replace-'+d and 'ready' in e['data']]
            must(ready==[keys[d],keys[d],fresh],'restart order')
        result['replaced']=len(keys)
        result['stateProof']=ev.sha(folder/'replacement.json')
    else:
        must(len(calls('introPublish'))==8 and len(calls('introState'))==4,'introduction count')
        must(sum(bool(e['data'].get('droppedIntro')) for e in trace)>=4,'unavailable transport')
        pairings=[]
        expected={k:set() for k in keys}
        for q,r in events:
            op=q['op']
            if not op.startswith('intro'):continue
            x=q['actor']
            must(r['before']==sorted(expected[x]),'previous state')
            if 'peer' in r:
                must(q['to']==[r['peer']],'unexpected peer')
                expected[x].add(r['peer'])
            must(r['after']==sorted(expected[x]),'contacts')
            if op in ('introFail','introRepeat','introExpired'):must(r.get('refused'),'expected refusal')
            if op=='introReply':
                must(not r.get('refused') and r['peer'] in r['after'],'reply')
                pairings.append([next(k for k,v in keys.items() if v==r['peer']),x])
        must(all(len(v)==2 for v in expected.values()) and len(pairings)==4 and
             len({a[-1]+b[-1] for a,b in pairings})==4,'directions')
        result['pairs']=pairings
    return result

if __name__=='__main__':
    reports=[verify.check(Path(f),Path(sys.argv[1]),review) for f in sys.argv[2:]]
    if not reports or len({k for p in reports for k in p['ids']})!=8*len(reports):
        raise ValueError('overlap')
    print(json.dumps(reports,indent=2))
