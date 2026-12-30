"""Read an entire retired D7 batch. Retain no bodies in the summary."""
from collections import Counter
import json
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'sync/check'))
from verify import ev, verify_transport, must, ALL, LINKS, ROOTS


def review(path,lib):
    read=lambda name: ev.read(path/(name+'.json'))
    candidate=read('candidate')
    f=candidate['frozen']
    real=bool(candidate['vm'])
    phones=set(read('retired')['phones'])
    must(real==read('retired')['vm']==read('devices')['real'] and not candidate['probe'],'execution mode')
    must(phones==({'U-A','V-A'} if real else set()),'retirement')
    must(f['files']['envelope_ffi.dll']==ev.sha(lib),'verifier')
    if real:
        must(f==ev.read(path.parent/'freeze.json') and read('vm-hashes')==f['files'],'binary identity')
    tr=[ev.loads(l) for l in (path/'trace.jsonl').read_text('utf8').splitlines()]
    must(not any('error' in x['data'] for x in tr),'worker error')
    def events(role,phase=None):
        return [e['data'] for e in tr if e['role']==role and (not phase or e['case']==phase)]
    def replies(d,phase):
        return [v['reply'] for v in events(d,phase) if 'reply' in v]
    if real:must(any(e.get('vm_tcp') for e in events('preflight')),'VM path')
    phases=['bind','baseline','space_recovery','after_interrupt','final']
    final=read('final')
    must(set(final)==ALL and len({s['key'] for s in final.values()})==4,'roles')
    messages=[]
    targets={}
    expected=[]
    keys={d:v['key'] for d,v in final.items()}
    for stage in phases:
        starts=events('start',stage)
        must(Counter(e['actor'] for e in starts)==Counter(ALL),'start coverage')
        must(all(e['fresh']==(stage=='bind') for e in starts),'store continuity')
        exchanges=events('exchange',stage)
        must(Counter(e['actor'] for e in exchanges)==Counter(ALL if stage in phases[1:4] else []),'traffic')
        for x in exchanges:
            d=x['actor']
            must(len(x['texts'])==1 and x['source']==keys[d] and set(x['targets'])==ALL-{d},'source')
            messages.append((x['texts'][0],d))
            must(len(set(x['ids']))==3 and not set(targets).intersection(x['ids']),'IDs')
            targets.update(dict.fromkeys(x['ids'],keys[d]))
            expected.append((x['ids'],Counter(keys[t] for t in ALL-{d})))
        for d in ALL:
            state=replies(d,stage)[-1]
            must(all(state[k]==final[d][k] for k in ('device','account','key','contacts','primary')),'identity')
            detailed=[v for v in replies(d,stage) if 'roster' in v and v.get('version')==2]
            must(detailed and all(v['roster']==final[d]['roster'] for v in detailed),'member list')
            must(state['primary']==(d in ROOTS) and state['bound'] and state['version']==2,'authority')
            planned=Counter((m,'outgoing' if s[0]==d[0] else 'incoming') for m,s in messages)
            must(Counter(tuple(x[:2]) for x in state['messages'])==planned,'conversation')
            if stage=='final':must(state==final[d],'final snapshot')
    must(len(set(m for m,_ in messages))==12,'unique text')
    diagnostics=any(Path(k).name=='diagnostic_log.dart' for k in f['source'])
    proofs={}
    for d in sorted(ALL):
        starts=[x['store'] for x in events('start') if x['actor']==d]
        must(len(set(starts))==1,'unexpected store')
        must(sum(v.get('not_primary') is True for v in replies(d,'bind'))==int(d in LINKS),'role refusal')
        barrier,=[x for x in events(d,'space_recovery') if 'barrier' in x]
        stop,=[x for x in events(d,'space_recovery') if x.get('aborted')]
        must(barrier['rows']==8 and barrier['barrier']==('transaction' if d in phones else 'before_replace'),'fault point')
        must(stop.get('stopped') if d in phones else stop['exit']==71,'worker termination')
        must(all(x.get('exit',0)==0 for x in events(d) if not x.get('aborted')),'unexpected exit')
        first,cap=[v['proof'] for v in replies(d,'baseline') if 'proof' in v]
        again,=[v['proof'] for v in replies(d,'after_interrupt') if 'proof' in v]
        must(cap['full'] and cap['restored'],'capacity')
        for r in [first,again]:
            must(r['marker_hits']==0 and r['scanned']>0,'marker leak')
            if d in phones:
                must(r['right_key'] and r['wrong_key_rejected'] and r['identity_rejected'] and r['quick_check']
                     and r['cipher'] and r['keystore']=='AndroidKeyStore/AES/GCM' and r['wal'] and r['synchronous']==2,'SQLCipher')
            else:
                must(r['slot_rejected'] and r['change_rejected'] and r['preserved'] and r['dpapi'],'vault')
        proofs[d]=dict(before=first,capacity=cap,cut=barrier,after=again)
        if diagnostics:
            report,=[v for v in replies(d,'final') if 'safe_export' in v]
            must(report['safe_export'] is True,'diagnostic export')
            proofs[d]['safe_export']=True
            if d not in phones:
                must(report['temporary']==0,'orphan file')
                proofs[d]['temporary_final']=report['temporary']
    replicas,audit,sent=verify_transport(path,lib,read,list(final.values()),targets,expected,final,set())
    files=[p for p in (path/'private').rglob('*') if p.is_file() and
           ('.sqlite3' in p.name or p.suffix=='.log')]+[path/'relay.log']
    must(len(files)>=3,'scan scope')
    for p in files:
        content=p.read_bytes()
        must(not any(m.encode() in content or m.encode('utf-16le') in content for m,_ in messages),'relay marker')
    return dict(real=real,verified=len(sent),logical=len(messages),denied=len(LINKS),devices=proofs,
                replicas=replicas,head=audit['head'],relay_files=len(files),relay_text_hits=0,
                inputs={p.name:ev.sha(p) for p in path.iterdir() if p.is_file() and p.name!='verified.json' and p.suffix in ('.json','.jsonl','.log')},
                formal_case_passed=False)


if __name__=='__main__':
    path,lib=map(Path,sys.argv[1:])
    result=review(path,lib)
    ev.write_new(path/'verified.json',result)
    print('real',result['real'],'signed',result['verified'],'head',result['head'])

