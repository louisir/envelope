"""Replay signed evidence and the original matrix. No interrupted or host-only run qualifies."""
import csv
import json
import sys
from collections import Counter
from contextlib import closing
from pathlib import Path

from ledger import check, sha
from review import ev
from same_restore_review import verify as restore
from guarded_review import verify as guarded
from namesake_review import verify as namesake
from watermark_review import verify as watermark
from limit_review import verify as limit
from causal_review import verify as causal
from unknown_review import verify as unknown
from pieces_review import verify as pieces
from legacy_review import verify as legacy
from ops_review import verify as ops
from deadline_review import verify as deadline
from untrust_review import verify as untrust
from retry_review import verify as retry
from badfiles_review import verify as badfiles
from receipt_run import CHANGES

ROOT=Path(__file__).resolve().parents[3]
OLD=ROOT/'artifacts/acceptance/Finish-20261229-2039'
BASE=ROOT/'artifacts/acceptance/P0-20261230-0403'
VERSIONS={'v7':OLD/'v7','v8':BASE,'v9':BASE/'v9','ops':BASE/'v9/ops'}
DIGESTS={'ops':'bfe128097ca5b632d449e2393556e05430f4379a175f9c85c544d1623ae352f6',
         'v7':'6086011326ae28fd1dcb935b20db27da714514b00d662959c67921b1c67e3906',
         'v8':'c7ba909320db1a23f5962741230c34f815523c3cb6b80a76bf6b5428a3615f8c',
         'v9':'c71716f9342269018afc5b2c17c74c749e1731bd18d0f1ce2b64f7aba97345bf'}
BATCHES=[
    ('v7','p0restore',300301,restore),
    ('v8','guarded_1',300304,guarded),
    ('v8','namesake_1',300305,namesake),
    ('v8','watermark_1',300306,watermark),
    ('v8','limitA_1',300307,limit),
    ('v8','limitW_1',300308,limit),
    ('v9','unknown_1',300311,unknown),
    ('v9','pieces_1',300312,pieces),
    ('v9','causal_1',300313,causal),
    ('ops','ops_1',300315,ops),
    ('v9','legacy_1',300316,legacy),
    ('v9','deadline_1',300317,deadline),
    ('v9','retry_1',300318,retry),
    ('v9','untrust_1',300319,untrust),
    ('v9','badfiles_1',300320,badfiles),
    ('v9','guarded_v9',300321,guarded),
    ('v9','restore_v9',300322,restore),
    ('v9','namesake_v9',300323,namesake),
    ('v9','watermark_v9',300324,watermark),
    ('v9','limitA_v9',300325,limit),
    ('v9','limitW_v9',300326,limit),
]
REPEATS={
    'guarded_v9':'guarded_1',
    'restore_v9':'p0restore',
    'namesake_v9':'namesake_1',
    'watermark_v9':'watermark_1',
    'limitA_v9':'limitA_1',
    'limitW_v9':'limitW_1',
}
NOTES={
    'NET-11':'LG 和 Windows 虚拟机拒绝指纹不一致的实验 TLS 服务，恢复原证书后四端通信正常。正式清单、有效期和节点挑战另验。',

    'MD-31':'合法单设备密封样本先做原接口往返验证，四端拒绝旧样本，新版拆封及在线消息正常。旧客户端登录与旧备份另验。',
    'OPS-03':'隔离双业务库从一致备份重建，保留三节点控制服务，复核已签和在途消息及新收发。未测控制服务丢失及跨故障域。',
    'NET-07':'陌生账户在前，合法消息随后。四端拒收与正常签收逐条复核。内层坏密文及拒收元数据留存另验。',
    'MD-20':'陌生账户永久拒绝，群前置事件缺失和设备目录 503 跨重启重试。未覆盖数据库故障与多页坏项。',
    'NET-08':'两类群主，关联设备先发下一版本群消息。待处理队列跨进程保留并各入库一次。正式候选另验。',
    'FILE-04':'尾片先到、缺片、重复及补齐签收经四端验证。LG 和本机分别拒收片哈希及总哈希错误的文件，正常样本通过。多片中段出错和其他收件端另验。',
    'ID-03':'已有数据下三类无效恢复词均被原生接口拒绝。身份替换界面和确认另验。',
    'CON-03':'两类公钥替换均被拒绝，有效预览不改状态。界面取消另验。',
    'CON-07':'同名不同密钥和自称已验证的消息未转移信任。未测正式界面显示。',
    'MD-07':'两平台审批七类无效请求和五类完成包。未覆盖全部协议变体。',
    'MD-10':'两平台分别批准至八个有效凭据，拒绝第九个，撤一补一。未测多管理端竞争和全量边界。',
    'MD-26':'重启拒绝旧版、换根、坏证书、重复设备和无效签名。有效期与合法签名的同版分叉另验。',
    'REC-01':'同平台在同一实机独立新目录恢复，三类群和文件重开复核。不同物理设备及界面另验。',
    'REC-06':'恢复后撤销再启动旧目录，旧凭据被拒绝。未验证同时活跃与迁移提示。',
    'REC-07':'注册后中断再重启导入，复核旧端撤销和新端收发。未覆盖导入写盘中断。',
    'MD-34':'两副本逐条复核七天截止。Android、Windows 各中断一次已存未回的投递，重启后截止不延长。切主、真实到期、限流和配额边界另验。',
}


def deadlines(folder,total):
    prior=None
    for dbfile in (folder/'private').rglob('*.sqlite3'):
        _,db=ev.db_read(dbfile)
        with closing(db):
            rows=[ev.loads(r[0]) for r in db.execute("select value from ha_objects where kind='mailbox'")]
        entries={r['binding']['envelope_id']:(int(r['created_at']),int(r['binding']['not_after'])) for r in rows}
        check(len(rows)==len(entries)==total and all(b-a==604800000 for a,b in entries.values()),'seven days')
        check(prior is None or entries==prior,'replica deadlines')
        prior=entries
    check(prior is not None,'no ttl records')


def build(library,write=False):
    previous=OLD/'ledger-1230/index.json'
    check(sha(previous)=='570d28fea1a94613a7219f312e4961e21bc1d40cc575c8657115c1b33ed5517b','prior ledger')
    data=ev.read(previous)
    items=data['instances']
    check(len(items)==406 and len({i['case_id'] for i in items})==176 and
          not data['first_stage_passed'] and not data['common_candidate'],'baseline')
    for version,base in VERSIONS.items():
        check(sha(base/'freeze.json')==DIGESTS[version],'manifest '+version)
        frozen=ev.read(base/'freeze.json')
        for k,v in frozen['source'].items():
            root=BASE/'before-v9' if version in ('v7','v8') and Path(k) in CHANGES else ROOT
            check(sha(root/k)==v,'source '+k)
        check(frozen['files']['envelope_ffi.dll']==sha(library),'library')
    proofs={}
    candidates={k:ev.read(v/'freeze.json') for k,v in VERSIONS.items()}
    check(all(candidates['ops'][k]==candidates['v9'][k] for k in ('files','apk','etcd')) and
          candidates['ops']['relay']!=candidates['v9']['relay'],'recovery variant')
    check(sha(BASE/'v9/checksum-freeze.json')=='a4a5fad56590fc38d2a3cda8f7ed8c03d4dcc07512bd197e56ccda093f39abb3','sender')
    seen=set()
    outcomes={}
    counts=Counter()
    codes=Counter()
    injected=refusals=0
    for version,name,vm,review in BATCHES:
        folder=VERSIONS[version]/name
        c=ev.read(folder/'candidate.json')
        check(c['vm']==vm and c['frozen']==ev.read(folder.parent/'freeze.json') and
              not c['probe'] and name not in proofs,'run')
        check(all(sha(ROOT/k)==v for k,v in c['extra'].items()),'test inputs')
        proof=folder/'verified.json'
        r=ev.read(proof)
        check(r==json.loads(json.dumps(review(folder,library))) and r['real'] and
              not r['formal_case_passed'] and r['trace']==sha(folder/'trace.jsonl') and
              set(r['replicas'])=={'S1','S2'} and c['scenario']==r['scenario'],'independent replay')
        if review==limit:check(r['owner']==('U-A' if name.startswith('limitA') else 'V-W'),'owner')
        deadlines(folder,r['signed'])
        ids=ev.read(folder/'audit.json')['ids']
        check(len(ids)==len(set(ids))==r['signed'] and seen.isdisjoint(ids),'overlapping or missing IDs')
        seen.update(ids)
        counts['v9' if version=='ops' else version]+=len(ids)
        outcomes[name]={k:v for k,v in r.items() if k not in ('head','statuses','replicas','trace','end')}
        if name in REPEATS:check(outcomes[name]==outcomes[REPEATS[name]],'repeat '+name)
        codes.update(r['statuses'])
        if review==retry:injected+=r['fixture_503']
        if review in (unknown,badfiles):refusals+=r['rejected']
        proofs[name]=dict(version=version,vm=vm,proof=sha(proof),trace=r['trace'],signed=r['signed'],
                          reviewer=sha(Path(sys.modules[review.__module__].__file__)))
        print(name,r['signed'],r['statuses'],flush=True)
    check(codes.get('503',0)==injected and all(k=='503' or int(k)<500 for k in codes),'unexpected 5xx')
    signed=sum(r['signed'] for r in proofs.values())
    check(len(seen)==signed and REPEATS.keys()<=proofs.keys(),'coverage')
    changes=[]
    for i in items:
        key=i['case_id']
        if key not in NOTES or (key=='REC-01' and i['instance'] not in ('REC-01_A-A','REC-01_W-W')) or (
                key=='MD-31' and not i['instance'].endswith('_legacy')):continue
        check(i['priority']=='P0' and i['scope']=='未测' and not i['formal_case_passed'],'old scope')
        i.update(scope='部分',note=NOTES[key],evidence=('D5私 D5群 ' if key=='REC-01' else '')+'收尾三')
        changes.append(i['instance'])
    check(set(NOTES)=={i['case_id'] for i in items if i['instance'] in changes},'instances')
    data['references']['收尾三']='validation/P0-20261230.md'
    data.update(counts=dict(Counter(i['scope'] for i in items)),
                priorities={p:dict(Counter(i['scope'] for i in items if i['priority']==p)) for p in data['priorities']},
                p0_by_client=dict(counts),p0_repeats=REPEATS,
                p0_dispatch={p.name:sha(p) for p in Path(__file__).parent.glob('repeat9*.py')},
                p0_source=sha(previous),p0_proofs=proofs,p0_delta=changes,p0_http=dict(codes),
                p0_outcomes=dict(signed=signed,delivered=signed-refusals,rejected=refusals),
                p0_injected_503=injected,p0_frozen=DIGESTS,p0_replay=sha(Path(__file__)))
    print(data['counts'],data['priorities']['P0'],sum(r['signed'] for r in proofs.values()),dict(codes))
    if write:
        out=BASE/'ledger'
        out.mkdir(exist_ok=False)
        (out/'index.json').write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n','utf8')
        with (out/'instances.csv').open('x',encoding='utf-8-sig',newline='') as f:
            writer=csv.DictWriter(f,fieldnames=list(items[0]))
            writer.writeheader()
            writer.writerows(items)


if __name__=='__main__':
    build(Path(sys.argv[1]),'--write' in sys.argv[2:])
