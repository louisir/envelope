"""Derive a second ledger without changing the first or counting an interrupted run."""
import csv
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

from ledger import check, sha
from edges_review import verify as android_cut
from matrix_review import verify as windows_cut
from oversize_review import verify as rejection
from rotation_review import verify as rotation
from sendcut_review import verify as sender_cut


def read(p):
    return json.loads(p.read_bytes())


def build(base,library,runs,write):
    root=Path(__file__).resolve().parents[3]
    previous=base/'ledger-final/index.json'
    data=read(previous)
    items=data['instances']
    check(len(items)==406 and not data['common_candidate'] and not data['first_stage_passed'],'original')
    versions={v:read(base/v/'freeze.json') for v in ('v4','v5','v6','v7')}
    vault=root/'apps/envelope_windows/Envelope.Windows.Core/Security/WindowsSecureStore.cs'
    for version,frozen in versions.items():
        for k,v in frozen['source'].items():
            path=root/k
            if version=='v4' and path==vault:
                path=base/'v4/before-state'/vault.name
            elif version=='v5' and path==vault:
                path=base/'v5/before-decode'/vault.name
            if version!='v7' and path in {root/'tests/stage1_windows/net01/Program.cs',
                                          root/'tests/stage1_windows/sync/Sync.cs'}:
                path=base/'v6/before-worker'/path.name
            check(sha(path)==v,'candidate source '+k)
        check(sha(library)==frozen['files']['envelope_ffi.dll'],'native')
    check(all(versions['v4'][k]==versions['v5'][k]==versions['v6'][k]==versions['v7'][k] for k in ('apk','etcd','relay')),'other changes')
    reviews={'waCut':android_cut,'awCut':windows_cut,'waSmall':windows_cut,
             'awSmall':windows_cut,'oversize':rejection,'rotation':rotation,
             'awSend':sender_cut,'waSend':sender_cut}
    proofs={}
    for name in runs:
        version,leaf=name.split('/')
        check(version in versions and Path(leaf).name==leaf and leaf not in ('','.','..'),'run path')
        folder=base/version/leaf
        frozen=versions[version]
        candidate=read(folder/'candidate.json')
        case=candidate['scenario']
        check(version==('v7' if case=='waSend' else 'v4'),'unexpected version')
        check(candidate['vm'] and not candidate['probe'] and candidate['frozen']==frozen,'candidate')
        check(case in reviews and case not in proofs and all(sha(root/k)==v
              for k,v in candidate['extra'].items()),'controller or repeat')
        verified=folder/'verified.json'
        r=read(verified)
        check(r==json.loads(json.dumps(reviews[case](folder,library))),'review mismatch')
        check(r['real'] and not r['formal_case_passed'] and r['scenario']==case and
              r['trace']==sha(folder/'trace.jsonl') and set(r['replicas'])=={'S1','S2'},'evidence')
        check(not any(int(k)>=500 for k in r['statuses']),'5xx')
        proofs[case]=dict(proof=sha(verified),trace=r['trace'],signed=r['signed'],run=name)
        print(name,r['signed'],r['statuses'],flush=True)
    check(proofs.keys()==reviews.keys(),'incomplete')
    changed=[]
    for item in items:
        key=item['case_id']
        if key=='FILE-02':
            note='补测 64 MiB 减 1 字节和超 1 字节拒绝，重启后无假成功。前序不同实验版本的尺寸证据单列，未验正式文件选择及错误提示。'
        elif key=='FILE-03':
            note='四端 64 MiB 双向收发进程中断，收件端续收，发件端只重投缺失的三份。各端重开只见一个完整文件。Windows 发件使用修复版，整套同版本回归、系统断网和界面另验。'
        elif key=='GRP-13':
            note='三个账户、五个客户端状态，四台设备。成员轮发文字和文件，一台关联端离线后补收。十人与二十人及正式界面另验。'
        else:
            continue
        check(item['scope'] in ('未测','部分'),'old classification')
        item.update(scope='部分',note=note,evidence=('收尾一 ' if key=='FILE-02' else '')+'收尾二')
        changed.append(item['instance'])
    check(len(changed)==10,'matrix')
    data['references']['收尾二']='validation/FINISH-20261230.md'
    data.update(counts=dict(Counter(i['scope'] for i in items)),
                priorities={p:dict(Counter(i['scope'] for i in items if i['priority']==p)) for p in data['priorities']},
                continuation_source=sha(previous),continuation_proofs=proofs,continuation_delta=changed)
    print(data['counts'],data['priorities'],sum(v['signed'] for v in proofs.values()))
    if write:
        out=base/'ledger-1230'
        out.mkdir(exist_ok=False)
        (out/'index.json').write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n','utf8')
        with (out/'instances.csv').open('x',encoding='utf-8-sig',newline='') as f:
            writer=csv.DictWriter(f,fieldnames=list(items[0]))
            writer.writeheader()
            writer.writerows(items)


if __name__=='__main__':
    args=sys.argv[3:]
    build(Path(sys.argv[1]),Path(sys.argv[2]),[n for n in args if n!='--write'],'--write' in args)
