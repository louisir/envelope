"""Read-only D3 evidence checks. CLI writes a new proof only after retirement."""
import json
import sys
from collections import Counter
from contextlib import closing
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[4]))
from scripts import acceptance_evidence as ev

ROOTS=('U-A','V-W')
LINKS=('U-W','V-A')
ALL=set(ROOTS+LINKS)
MATE=dict(zip(ROOTS,LINKS))|dict(zip(LINKS,ROOTS))


def must(ok,what):
    if not ok:
        raise ValueError(what)


def verify(folder,library):
    def read(name):
        return ev.read(folder/(name+'.json'))
    c=read('candidate')
    real=bool(c['vm'])
    count=20 if real else 2
    retired=read('retired')
    frozen=c['frozen']
    must(not c['probe'] and retired['vm']==real and read('devices')['real']==real,'run type')
    must(frozen['files']['envelope_ffi.dll']==ev.sha(library),'native verifier')
    if real:
        must(frozen==ev.read(folder.parent/'freeze.json') and read('vm-hashes')==frozen['files'],'candidate')
        must(set(retired['phones'])=={'U-A','V-A'},'phone retirement')
    tr=[ev.loads(line) for line in (folder/'trace.jsonl').read_text(encoding='utf8').splitlines()]
    must(all('error' not in e['data'] and e['data'].get('exit',0)==0 for e in tr),'worker failure')
    if real:must(any(e['role']=='preflight' and e['data'].get('vm_tcp') for e in tr),'VM preflight')
    def events(role,phase=None):
        return [e['data'] for e in tr if e['role']==role and (phase is None or e['case']==phase)]
    def replies(d,phase):
        return [x['reply'] for x in events(d,phase) if 'reply' in x]
    def last(d,phase):
        return replies(d,phase)[-1]
    stores={}
    for phase in ('first','restart','chat','persist','revoked','old','rebind','after','final-old'):
        actors=set(ROOTS) if phase=='revoked' else set(LINKS) if phase in ('old','final-old') else ALL
        starts=events('start',phase)
        must({s['actor'] for s in starts}==actors and len(starts)==len(actors),'session inventory')
        stores[phase]={s['actor']:s['store'] for s in starts}
        for d in actors:
            records=events(d,phase)
            # The new Android store is initialized in a separate process
            # after the revoked session exits, before its rebind request.
            init=real and phase=='old' and d=='V-A'
            if real and d.endswith('-A'):
                lifecycle=[r.get('mode',r.get('exit')) for r in records if 'mode' in r or 'exit' in r]
                must(lifecycle==['sync',0]+(['init',0] if init else []),'phone session boundaries')
            must([r['exit'] for r in records if 'exit' in r]==([0,0] if init else [0]),'device exit')
            must([r['bound'] for r in records if 'ready' in r]==[not (phase=='first' or phase=='rebind' and d in LINKS)],'reopen')
            prior='rebind' if phase in ('rebind','after') and d in LINKS else 'first'
            must(stores[phase][d]==stores[prior][d],'persistent store')
    must(len(set(stores['first'].values())|set(stores['rebind'].values()))==6,'isolated stores')
    roots={d:last(d,'first')['account'] for d in ROOTS}
    before={d:last(d,'first') for d in ALL}
    after={d:last(d,'after') for d in ALL}
    old={before[d]['key'] for d in LINKS}
    must(len(set(roots.values()))==2 and len({v['key'] for v in before.values()}|{v['key'] for v in after.values()})==6,'fresh keys')
    must(len({v['device'] for v in before.values()}|{v['device'] for v in after.values()})==6,'fresh devices')
    for root in ROOTS:
        mate=MATE[root]
        peer=next(v for k,v in roots.items() if k!=root)
        revoked=last(root,'revoked')
        ro=next(r['roster'] for r in replies(root,'revoked') if 'roster' in r)
        initial=replies(root,'first')[0]['roster']
        for v,roster in enumerate([initial,before[root]['roster'],ro,after[root]['roster']],1):
            live={before[root]['key']}
            if v in (2,4):live.add((before if v==2 else after)[mate]['key'])
            must(roster['roster_version']==v and roster['root_contact']['key_id']==roots[root],'roster version')
            must({m['device_contact']['key_id'] for m in roster['devices']}==live,'membership')
            must(roster['revoked_device_ids']==([] if v<3 else [before[mate]['device']]),'permanent revocation')
        for phase,group in [('first',before),('rebind',after)]:
            rr=replies(mate,phase)
            request=rr[0]['request']
            package=next(r['approval'] for r in replies(root,phase) if 'approval' in r)
            must(request==package['pairing_request'] and request['challenge']==package['certificate']['pairing_challenge']
                and request['device_id']==group[mate]['device'] and package['contacts_envelope_b64'],'approval')
            must(rr[-1]['roster']==package['roster']==group[root]['roster'] and not rr[-1]['messages'],'snapshot boundary')
        for d in (root,mate):
            for phase in ('first','restart','chat','persist','after'):
                snap=last(d,phase)
                ref=(after if phase=='after' else before)[d]
                must(snap['account']==roots[root] and snap['key']==ref['key'] and snap['device']==ref['device']
                    and snap['primary']==(d==root) and snap['bound'],'root isolation')
                must(snap['contacts']=={peer:('snapshot-' if phase=='first' else 'final-')+root},'contact restart')
            must(last(d,'persist')['roster']==before[root]['roster'],'before revocation')
        for phase in ('old','final-old'):
            r=last(mate,phase)
            must(r.get('denied')=='AUTH_FAILED' and r['key']==before[mate]['key']
                 and r['messages']==last(mate,'persist')['messages'] and r['received']==last(mate,'persist')['received'],'revoked history')
            must(any(a.get('http','').endswith('/pull') and a['status']==403 for a in events(mate,phase)),'server refusal')
    must({r['actor'] for r in events('read')}==ALL and len(events('read'))==4,'read directions')
    # Pair persisted responses with the initiating command, independently of
    # the summary events. A later re-add must not mask a missed deletion.
    latest={}
    last_command=None
    contact_checks=read_checks=0
    for e in tr:
        x=e['data']
        if e['role']=='command':
            if x['op'] in ('edit','delete','add','read'):
                last_command=x
                if x['op']=='read':
                    for d in (x['actor'],MATE[x['actor']]):
                        must(any(m[1]=='incoming' and not m[2] for m in latest[d]['messages']),'unread before')
        elif 'reply' in x and e['role'] in ALL:
            latest[e['role']]=x['reply']
        elif e['role']=='exchange' and x['action']!='text':
            d=x['actor']
            must(last_command and last_command['actor']==d and last_command['op']==x['action'],'command order')
            if x['action']=='read':
                for k in (d,MATE[d]):
                    must(all(m[2] for m in latest[k]['messages'] if m[1]=='incoming'),'read after')
                read_checks+=1
            else:
                peer=next(v for k,v in roots.items() if k[0]!=d[0])
                expected={} if x['action']=='delete' else {peer:last_command['remark']}
                must(latest[d]['contacts']==latest[MATE[d]]['contacts']==expected,'contact mutation')
                contact_checks+=1
            last_command=None
    must((contact_checks,read_checks)==(8,4),'state transitions')
    for d in ALL:
        r=last(d,'persist')
        must(len(r['messages'])==4 and sum(m[1]=='incoming' and m[2] for m in r['messages'])==2,'read restart')
    targets={}
    texts={}
    exchanges=[]
    for e in tr:
        if e['role']!='exchange':continue
        t=e['data']
        phase=e['case']
        sender=t['actor']
        devices=after if phase=='after' else before
        active=set(ROOTS) if phase=='revoked' else ALL
        expected=(active-{sender}) if t['action']=='text' else {MATE[sender]}
        must(set(t['targets'])==expected and sender in active and t['source']==devices[sender]['key'],'routing')
        copies=len(t['texts']) or 1
        must(len(t['ids'])==len(expected)*copies,'fanout')
        for i in t['ids']:
            must(i not in targets,'duplicate id')
            targets[i]=devices[sender]['key']
        exchanges.append((t['ids'],Counter([devices[d]['key'] for d in expected]*copies)))
        for text in t['texts']:
            must(text not in texts,'duplicate text')
            texts[text]=(sender,phase)
    must(Counter(phase for _,phase in texts.values())=={'chat':4,'revoked':count*2,'after':2},'texts')
    must(Counter(t['action'] for t in events('exchange'))==dict(edit=4,delete=2,add=2,read=4,
        text=6+2*((count+4)//5)),'controls')
    states=[last(d,'after') for d in ALL]+[last(d,'final-old') for d in LINKS]
    for d in ALL:
        actual=last(d,'after')['messages']
        expected=[[text,'outgoing' if d[0]==sender[0] else 'incoming'] for text,(sender,phase) in texts.items()
                  if d in ROOTS or phase=='after']
        must(sorted(m[:2] for m in actual)==sorted(expected),'visible history')
    replicas,audit,sent=verify_transport(folder,library,read,states,targets,exchanges,after,old)
    return dict(real=real,first_links=2,relinks=2,roster_versions=[1,2,3,4],reads=4,contact_changes=8,
        texts=len(texts),offline_texts=count*2,revoked_refusals=4,verified=len(sent),replicas=replicas,
        statuses=dict(Counter(e['data']['status'] for e in tr if 'http' in e['data'])),
        trace=ev.sha(folder/'trace.jsonl'),head=audit['head'],end=retired['at'])


def verify_transport(folder,library,read,states,targets,exchanges,after,old,*,roots=ROOTS):
    must(sorted(k for r in states for k in r['received'])==sorted(targets),'device receipts')
    sent={}
    for r in states:
        for i,v in r['sent'].items():
            must(i not in sent and targets[i]==r['key'] and v[2]=='delivered','sender terminal')
            sent[i]=v[0]
    must(set(sent)==set(targets),'outbox')
    for ids,expected in exchanges:
        must(Counter(sent[i] for i in ids)==expected,'recipient mapping')
    audit=read('audit')
    must(audit==read('host-inventory') and audit['verified'] and audit['result_guards_verified']==len(sent)
         and not audit['direct_ids'] and sorted(audit['ids'])==sorted(sent),'control inventory')
    native=ev.NativeVerifier(library)
    replicas={}
    prior=None
    for p in (folder/'private').rglob('*.sqlite3'):
        inv=ev.collect('server',p,p.stem,folder.name,'NET-01')
        sc=inv['scope']
        must(sc['node_id']==p.stem and sc['cluster_id']==read('relay')['config']['cluster_id']
             and int(sc['applied_index'])==audit['head'],'replica scope')
        bodies={}
        for row in inv['records']:
            b,r=row['binding'],row['result']
            i=b['envelope_id']
            must(row['terminal'] and b['sender_key_id']==targets[i] and b['recipient_key_id']==sent[i]
                and int(r['received_at'])<int(b['not_after']) and i not in bodies,'receipt binding')
            must(native.call(op='verify_result',contact=row['contact'],binding=b,result=r)['outcome']=='delivered','signature')
            bodies[i]=(b,r)
        must(set(bodies)==set(sent) and (prior is None or bodies==prior),'replica match')
        prior=bodies
        _,db=ev.db_read(p)
        with closing(db):
            must(db.execute('pragma quick_check').fetchone()[0]=='ok','database')
            def rows(kind):
                return [ev.loads(r[0]) for r in db.execute('select value from ha_objects where kind=?',(kind,))]
            guards=rows('recipient_result')
            must(len(guards)==len(sent) and all(r['result']==bodies[r['result']['envelope_id']][1]
                and r['recipient_contact']['key_id']==sent[r['result']['envelope_id']] for r in guards)
                and {r['result']['envelope_id'] for r in guards}==set(sent),'detached results')
            rosters=rows('device_roster')
            members=rows('device_member')
            must(len(rosters)==len(roots) and all(after[d]['roster'] in rosters for d in roots),'roster replicas')
            must(len(members)==len(after)+len(old) and {m['certificate']['device_contact']['key_id'] for m in members if not m['active']}==old
                 and {m['certificate']['device_contact']['key_id'] for m in members if m['active']}==
                 {r['key'] for r in after.values()},'membership replicas')
        replicas[p.stem]=inv['source_sha256']
    must(set(replicas)=={'S1','S2'},'replication')
    return replicas,audit,sent


if __name__=='__main__':
    folder,library=map(Path,sys.argv[1:])
    proof=verify(folder,library)
    ev.write_new(folder/'verified.json',proof)
    print(json.dumps(proof))
