"""Supplement the sealed P0 evidence with full group rotations, without cross-run credit."""
from pathlib import Path
from collections import Counter
import sys
import csv
import json

from p0_ledger import BASE, ROOT, VERSIONS, DIGESTS, deadlines, check, sha, ev
from capacity_review import verify
from capacity_pages import audit
from capacity_clean_review import inspect_run

INDEX=BASE/'ledger/index.json'
LAB=BASE/'v9'


def build(lib,folders,output=None):
    check(sha(INDEX)=='ce163a4dc1b5321c0198216d5319e7b59be5f074067a7cdc1f4a4cef42ac1649','base')
    data=ev.read(INDEX)
    ids=set()
    vms=set()
    for name,p in data['p0_proofs'].items():
        site=VERSIONS[p['version']]/name
        check(p['proof']==sha(site/'verified.json') and p['trace']==sha(site/'trace.jsonl'),'proof changed')
        ids.update(ev.read(site/'audit.json')['ids'])
        vms.add(p['vm'])
    check(len(ids)==data['p0_outcomes']['signed']==846,'prior IDs')
    check(sha(LAB/'freeze.json')==DIGESTS['v9'],'client')
    client=ev.read(LAB/'freeze.json')
    measurements={}
    cases={}
    http=Counter()
    for folder in folders:
        folder=folder.resolve(strict=True)
        c=ev.read(folder/'candidate.json')
        f=c['frozen']
        check(not c['probe'] and c['vm'] and c['vm'] not in vms and
              all(sha(ROOT/k)==v for d in (c['extra'],f['source']) for k,v in d.items()),'batch')
        vms.add(c['vm'])
        check(all(f[k]==client[k] for k in ('apk','files','etcd')) and
              c['generated']==ev.read(LAB/'preflight2/candidate.json')['generated'],'same client')
        r=ev.read(folder/'verified.json')
        clean=folder.with_suffix('.streams.json').is_file()
        replay=inspect_run if clean else verify
        check(r==json.loads(json.dumps(replay(folder,lib))) and r['real'] and
              not r['formal_case_passed'] and r['trace']==sha(folder/'trace.jsonl'),'full replay')
        n=r['members']
        if n==10:check(folder.parent==LAB and f==client,'original lab')
        else:check(n==20 and folder.parent==LAB/'capacity' and
                   sha(folder.parent/'freeze.json')=='e712e8eda5b608ab6d3d858c665da17536bfe3613b79d32dc069f12737fc103a' and
                   f['relay']=='e8d91727cc3d383d857ab713c728ae358c7704764c8600ab8a06e178d7a05177','paged lab')
        repeats=audit([
            ev.loads(x) for x in (folder/'trace.jsonl').read_bytes().splitlines()])
        current=ev.read(folder/'audit.json')['ids']
        check(len(current)==len(set(current))==r['signed'] and ids.isdisjoint(current),'IDs')
        ids.update(current)
        deadlines(folder,r['signed'])
        http.update(r['statuses'])
        role={'U-A':'A','V-W':'W'}[r['owner']]
        policy='ordinary' if r['policy']=='normal' else r['policy']
        key=f'GRP-13_owner-{role}_{policy}'
        case=cases.setdefault(key,{})
        if clean:
            check(n in case and r['vm_clean'],'standalone cleanup recheck')
        else:
            check(n not in case,'repeat in matrix')
            case[n]=folder.name
        measurements[folder.name]=dict(vm=c['vm'],trace=r['trace'],proof=sha(folder/'verified.json'),
            cleanup_repeat=clean,signed=r['signed'],redeliveries=repeats,files=r['files'],offline=r['offline_received'],instance=key,members=n,
            freeze=sha(folder.parent/'freeze.json'),path=folder.relative_to(BASE).as_posix())
        print(folder.name,r['signed'],r['offline_received'],repeats,flush=True)
    rows={i['instance']:i for i in data['instances']}
    for key,sizes in cases.items():
        entry=rows[key]
        check(entry['scope']=='部分' and not entry['formal_case_passed'],'partial')
        sizes='、'.join(map(str,sorted(sizes)))
        entry.update(note=f'前轮三人群另列。本轮 {sizes} 人群轮发文本、文件和离线补收通过，四台设备加独立本机账户。统一候选、正式界面和容量目标另验。',evidence='收尾二 收尾三')
    matrix=[v for v in measurements.values() if not v['cleanup_repeat']]
    stats=dict(matrix_batches=len(matrix),matrix_signed=sum(v['signed'] for v in matrix),
               matrix_offline=sum(v['offline'] for v in matrix),matrix_files=sum(v['files'] for v in matrix),
               matrix_repulls=sum(v['redeliveries'] for v in matrix),
               repeats=len(measurements)-len(matrix))
    if output:
        check(len(cases)==6 and all(set(x)=={10,20} for x in cases.values()) and
              stats['matrix_batches']==12 and stats['matrix_signed']==9540 and stats['matrix_offline']==336
              and stats['matrix_files']==3360,'group matrix')
    data.update(capacity_stats=stats,all_outcomes=dict(signed=len(ids),delivered=len(ids)-8,rejected=8),
                capacity_batches=measurements,capacity_http=dict(http),capacity_script=sha(Path(__file__)),
                capacity_source=sha(INDEX),capacity_signed=len(ids)-846,unique_signed=len(ids))
    print(len(measurements),len(ids)-846,len(ids),dict(http))
    if output:
        output.mkdir(exist_ok=False)
        (output/'index.json').write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n','utf8')
        with (output/'instances.csv').open('x',encoding='utf-8-sig',newline='') as f:
            writer=csv.DictWriter(f,fieldnames=list(data['instances'][0]))
            writer.writeheader()
            writer.writerows(data['instances'])


if __name__=='__main__':
    folders=[LAB/x for x in sys.argv[2:] if x!='--write']
    check(folders,'no batches')
    build(Path(sys.argv[1]),folders,BASE/'group-ledger' if '--write' in sys.argv[2:] else None)

