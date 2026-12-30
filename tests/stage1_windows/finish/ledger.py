"""Supplement the last D7 ledger without overwriting it or promoting partial samples."""
import csv
import hashlib
import json
from collections import Counter
from pathlib import Path
import sys


def check(value,detail):
    if not value:
        raise ValueError(detail)


def sha(p):
    with p.open('rb') as f:
        return hashlib.file_digest(f,'sha256').hexdigest()


NOTES={
    'NET-03':'四端原信封恢复。中断位于首个中继存储请求前或响应返回前，未覆盖全部路径。',
    'NET-04':'收件已提交时打断签收请求或响应，重启后仅一条。解密后事务前及具体 UI 时点另验。',
    'MD-17':'出站持久化、中途退出和原件重试，未切换系统网络。',
    'MD-21':'首次投递前中断后保留三个目标的原始 ID。更早的落盘故障组合另验。',
    'MD-22':'业务与签收记录重启复读，提交前后响应中断后对账。事务内部全切点另验。',
    'MD-19':'签收中断后重复拉取未新增业务行，跨账户同逻辑 ID 隔离和乱序另验。',
    'FILE-02':'0、1 字节和 4 MiB 上下各 1 字节及整值的双向文件，逐端核对 SHA-256。64 MiB 组合另验。',
    'MD-08':'审批端完成后两对设备均退出，重启后原请求端凭原包完成。未覆盖发布内部各故障点。',
    'MD-13':'两轮联系人并发备注，删除重启再添加。更旧墓碑重放、认证冲突及真实 UI 待验。',
    'GRP-11':'创建端分平台，群主关联端部分发送改名控制后被中断，复核子信封、成员、版本和新发言。其他控制与网络切点待验。',
    'REC-04':'关联端自动归档被接受，撤销后拒绝同一份。自然到期、正式目录与磁盘满另验。',
    'REC-02':'损坏归档拒绝后重试，核对原历史。完整错误输入组合另验。',
    'MD-27':'导出端撤销后，同一归档被拒绝，旧设备重新上线被拒绝。',
    'MD-28':'撤销后旧端重连被拒，剩余设备继续通信。'
}


def main(previous,out,*runs):
    data=json.loads(previous.read_bytes())
    items=data['instances']
    check(len(items)==406 and not data['first_stage_passed'] and not data['common_candidate'],'original')
    baseline=json.loads((out/'freeze.json').read_bytes())
    frozen=json.loads((out/'v2/freeze.json').read_bytes())
    check(all(baseline[k]==frozen[k] for k in ('files','relay','etcd')) and
          baseline['apk']!=frozen['apk'] and baseline['source'].items()<=frozen['source'].items(),'upgrade')
    root=Path(__file__).resolve().parents[3]
    for k,v in frozen['source'].items():
        if sha(root/k)!=v:
            name=Path(k).name
            archive='v3/before-projection' if name=='android_relay_ha_store.dart' else 'v2/before-source'
            check(name in ('EnvelopeClientEngine.MultiDevice.cs','android_db_store.dart','android_relay_ha_store.dart')
                  and sha(out/archive/name)==v,'archived source')
    proofs={}
    for run in runs:
        folder=out/run
        p=folder/'verified.json'
        r=json.loads(p.read_bytes())
        c=json.loads((folder/'candidate.json').read_bytes())
        expected=baseline if run=='messages' else frozen
        if r['scenario'] in ('maximum','reverse'):
            version=folder.parent
            check(version in (out/'v3',out/'v4'),'version')
            expected=json.loads((version/'freeze.json').read_bytes())
            for k,v in expected['source'].items():
                if sha(root/k)!=v:
                    name=Path(k).name
                    check(version==out/'v3' and name in ('android_db_store.dart','android_relay_ha_store.dart')
                          and sha(version/'before-projection'/name)==v,'large sources')
        if r['scenario']=='reverse':
            check(r['sender']=='V-A' and r['size']==64*1024**2 and r['signed']==384 and
                  r['verified_copies']==4 and 0<r['partial']<128,'reverse partial')
        if r['scenario']=='maximum':
            check(r['reviewer']==sha(Path(__file__).with_name('large_recheck.py')) and
                  r['size']==64*1024**2 and r['signed']==384 and r['verified_copies']==4,'file recheck')
        check(c['frozen']==expected and c['vm'] and r['real'] and not c['probe'],'real')
        check(r['trace']==sha(folder/'trace.jsonl') and r['scenario']==c['scenario'],'trace')
        check(not r['formal_case_passed'] and set(r['replicas'])=={'S1','S2'},'proof')
        check(not any(int(k)>=500 for k in r['statuses']),'5xx')
        check(all(sha(root/k)==v for k,v in c['extra'].items()),'controller')
        check(r['scenario'] not in proofs,'no splicing')
        proofs[r['scenario']]={'run':run,'signed':r['signed'],'proof':sha(p),'trace':r['trace']}
    check(set(proofs)>={'messages','files','contacts','groups','backups'},'scenarios')
    if 'maximum' in proofs:
        NOTES['FILE-02']='双向小文件与 4 MiB 边界，另验 Windows 发送 64 MiB。仍缺另一方向与完整上限组合。'
    changed=[]
    for i in items:
        note=NOTES.get(i['case_id'])
        if i['instance']=='FILE-02_A-W':
            note='双向小文件及 4 MiB 边界已核对。Android 发送 64 MiB 及上限前后 1 字节待验。'
        if i['case_id']=='FILE-02' and {'reverse','maximum'}<=proofs.keys():
            note='双向小文件、4 MiB 边界及 64 MiB 整值已核对。64 MiB 前后各 1 字节另验。'
        if not note:
            continue
        check(i['scope'] in ('未测','部分'),'unexpected prior classification')
        i['note']=note if i['scope']=='未测' else i['note']+'。'+note
        i['scope']='部分'
        i['evidence']=(i['evidence']+' ' if i['evidence']!='分期' else '')+'收尾一'
        changed.append(i['instance'])
    data['references']['收尾一']='validation/FINISH-20261229.md'
    data.update(counts=dict(Counter(i['scope'] for i in items)),priorities={
        k:dict(Counter(i['scope'] for i in items if i['priority']==k)) for k in data['priorities']},
        finish_source=sha(previous),finish_proofs=proofs,finish_delta=changed)
    target=out/('ledger-final' if 'reverse' in proofs else 'ledger')
    target.mkdir(exist_ok=False)
    (target/'index.json').write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n','utf8')
    with (target/'instances.csv').open('x',encoding='utf-8-sig',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=list(items[0]))
        writer.writeheader()
        writer.writerows(items)
    print(data['counts'],data['priorities'],len(changed))


if __name__=='__main__':
    main(Path(sys.argv[1]),Path(sys.argv[2]),*sys.argv[3:])

