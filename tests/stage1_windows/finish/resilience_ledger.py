"""Separate recovery evidence and next actions from the immutable product matrix."""
from pathlib import Path
from collections import Counter
import argparse
import csv
import hashlib
import io
import json
import sys
from resilience_review import verify, must, ev

ROOT=Path(__file__).resolve().parents[3]
BASE=ROOT/'artifacts/acceptance'
HERE=BASE/'Recovery-20261230-1657'
PRIOR=BASE/'Continue-20261230-0838'
OLD=BASE/'P0-20261230-0403'
FINGERPRINT='0505d2d5fa98819f819d467dcedf0b29115f59d18d7bf590ab9191f2fe2ca814'


def previous():
    path=PRIOR/'supplement/index.json'
    must(ev.sha(path)==FINGERPRINT,'previous index')
    prev=ev.read(path)
    source=PRIOR/'ledger/index.json'
    must(ev.sha(source)==prev['prior'],'original index')
    data=ev.read(source)
    targets={'v7':BASE/'Finish-20261229-2039/v7','v8':OLD,'v9':OLD/'v9','ops':OLD/'v9/ops',
             'v10':PRIOR/'v10','v11':PRIOR/'v11','v12':PRIOR/'v12'}
    seen=set()
    for group in (data['p0_proofs'],data['capacity_batches'],data['continuation']['proofs']):
        for key,p in group.items():
            folder=OLD/p['path'] if 'path' in p else targets[p['version']]/key
            ids=ev.read(folder/'audit.json')['ids']
            must(len(ids)==len(set(ids))==p.get('result',p)['signed'] and seen.isdisjoint(ids),'old batch')
            seen.update(ids)
    for batch in prev['batches'].values():
        must(seen.isdisjoint(batch['ids']) and len(set(batch['ids']))==8,'prior supplement')
        seen.update(batch['ids'])
    must(len(seen)==18986,'baseline')
    return prev,seen


def check_run(folder,lib,seen):
    fixed=folder.parent==HERE/'retry'
    probe=ev.read(folder.parent/'preflight2/candidate.json')
    c=ev.read(folder/'candidate.json')
    must(probe['probe'] and probe['frozen']==c['frozen'] and c['platforms']==probe['platforms'],'preflight')
    for path,digest in {**c['frozen']['source'],**c['extra']}.items():
        archived=HERE/'retry/before'/path
        p=archived if not fixed and archived.is_file() else ROOT/path
        must(ev.sha(p)==digest,'changed '+path)
    result=verify(folder,lib)
    must(result['real'] and result['signed']==24 and json.loads(json.dumps(result))==ev.read(folder/'verified.json'),'replay')
    ids=ev.read(folder/'audit.json')['ids']
    must(len(ids)==len(set(ids))==24 and seen.isdisjoint(ids),'reused ID')
    seen.update(ids)
    if fixed or result['mode']=='limited':
        must(min(result['wait_ms'].values())>=990,'explicit backoff')
    trace=[ev.loads(line) for line in (folder/'trace.jsonl').read_text('utf8').splitlines()]
    messages=[e['data'] for e in trace if e['role']=='exchange']
    # The only stimulus before each original request completes is a single text command.
    before={}
    for item in trace:
        if item['case']!='continuous':continue
        if item['role']=='command':op=item['data']['op']
        if 'reply' in item['data'] and op=='text':
            sent=item['data']['reply']['sent']
            batch=messages[len(before)]
            must(batch['actor']==item['role'] and all(sent[i][2]!='delivered' for i in batch['ids']),
                 'delivery before recipient pull')
            before[batch['ids'][0]]=True
    must(len(before)==8,'send observations')
    result.update(vm=c['vm'],apk=c['frozen']['apk'],messages=8,pre_ack_checks=24,
                  ids_sha256=hashlib.sha256('\n'.join(sorted(ids)).encode()).hexdigest())
    return result

# The verdict concerns the observed communication path only. UI, quotas,
# topology, deadlines and release sign-off retain their separate requirements.
observed={
    'MD-14':'四端轮发，逐条核实两个对端及一个己方镜像，原文和方向一致。N1 时延另计。',
    'MD-16':'收件前无假送达，三份独立最终签收与双库一致。显示状态另计。',
    'MD-25':'提交前 503、已提交后丢响应、429 和连接关闭后原操作收敛，后续新消息正常。未切换主机网络。',
    'OPS-01':'503 和丢回执后不用重发或重启，反向新消息正常。未操作正式 DNS。',
    'OPS-02':'临时限流解除后自动重试。长期满盘和各层配额分别保留。',
}
prior_recovery={
    'FILE-03':'双向大附件中断后续传',
    'FILE-04':'分片乱序、重复及缺片补齐',
    'GRP-04':'无信任时拒发，重新信任后可发',
    'GRP-11':'改名控制部分送达后恢复及新消息',
    'NET-02':'四端静置重启后积压收齐，未替代单端前台恢复性能',
    'NET-03':'发件端中断后原编号恢复',
    'NET-04':'签收打断后无重复入库',
    'NET-05':'测试库写入打断后重启补收',
    'NET-06':'临时目录拒写后恢复',
    'NET-07':'陌生账户未阻塞后续合法消息',
    'NET-08':'未来版本消息在前置事件到达后恢复',
    'MD-08':'审批后退出，原请求端重启完成绑定',
    'MD-17':'已落盘待发恢复',
    'MD-20':'暂时查询故障后原编号重试',
    'MD-21':'首次发送前中断后保留三份目标',
    'MD-22':'提交和签收响应中断后复读',
    'MD-28':'撤销后拒绝旧设备，剩余设备继续收发',
    'OPS-03':'隔离业务库一致恢复后可继续收发',
    'REC-02':'错误导入保留原数据，正确样本可恢复',
    'REC-07':'换机注册后中断，重启后新端继续通信',
}
hands=set('ID-01 ID-02 ID-03 ID-04 CON-01 CON-03 CON-04 CON-05 CON-07 MSG-01 MSG-02 MSG-05 MSG-06 FILE-01 FILE-02 FILE-05 FILE-08 OFF-01 OFF-02 OFF-03 GRP-01 GRP-10 MD-05 MD-06 MD-23 MD-24 MD-29 MD-30 SEC-01 SEC-02 SEC-10 UX-05 UX-06 UX-07'.split())
conditions=set('MD-01 MD-02 MD-03 MD-31 MD-34 MD-35 MD-36 NET-09 NET-10 MSG-03 REC-03 REC-04 GRP-12 GRP-13'.split())


def triage(original):
    by_id={}
    with (PRIOR/'supplement/interaction.csv').open(encoding='utf-8-sig') as src:
        for r in csv.DictReader(src):by_id[r['实例']]=r['所需条件']
    must(len(by_id)==55,'conditions')
    rows=[]
    for row in original:
        key=row['case_id']
        if row['scope'] not in ('部分','阻塞'):continue
        inst=row['instance']
        comment=''
        if key in observed:
            status='本轮恢复已核实'
            comment=observed[key]
        elif key in prior_recovery:
            status='已有恢复样本'
            comment=prior_recovery[key]+'。只沿用已验证场景，不推定其他切点。'
        elif inst in by_id:
            condition=by_id[inst]
            status='需环境或外部入口' if condition in ('正式安装或旧版升级环境','YourTurn 实际入口') else '需真人操作'
            comment=condition
        elif key in hands:
            status='需真人操作'
            comment='核对前台、实际存储、交互或可见结果。已有通信样本不重复计。'
        elif key in conditions:
            status='需环境或外部入口'
            comment='核对版本、容量、真实网络、时间或统一环境，不归为通信异常。'
        else:
            status='其他功能与边界'
            comment='按原记录保留功能范围，不能用临时异常可恢复替代权限、数据或兼容性验证。'
        rows.append(dict(instance=inst,priority=row['priority'],next=status,decision=comment,
                         original_scope=row['scope'],title=row['title'],evidence=row['evidence'],
                         previous_note=row['note'],specification=row['specification']))
    must(len(rows)==len({x['instance'] for x in rows})==305,'coverage')
    return sorted(rows,key=lambda x:(x['priority'],x['instance']))

def main():
    p=argparse.ArgumentParser()
    p.add_argument('library',type=Path)
    p.add_argument('--write',action='store_true')
    args=p.parse_args()
    old,seen=previous()
    rows=triage(old['instances'])
    batches={}
    fixed=[path.parent for path in sorted((HERE/'retry').glob('*/verified.json')) if
           ev.read(path)['real'] and ev.read(path)['mode']=='after']
    must(len(fixed)==1,'one fixed rerun')
    for folder in [*(HERE/(k+'_1') for k in ('after','disconnect','busy','limited')),*fixed]:
        batches[folder.relative_to(HERE).as_posix()]=check_run(folder,args.library,seen)
    must(len({v['vm'] for v in batches.values()})==5 and len(seen)==19106,'real inventory')
    report=dict(previous=FINGERPRINT,signed=len(seen)-18986,logical=40,real_batches=batches,
                original=old['counts'],first_stage_passed=False,
                by_next={k:dict(Counter(i['priority'] for i in rows if i['next']==k))
                         for k in sorted({i['next'] for i in rows})})
    dest=HERE/'review'
    if args.write:dest.mkdir()
    def save(name,data):
        path=dest/name
        if args.write:
            with path.open('xb') as f:f.write(data)
        must(path.read_bytes()==data,'ledger '+name)
    for name,items in [('remaining',rows),('hands_on',[r for r in rows if r['next']=='需真人操作'])]:
        raw=io.StringIO(newline='')
        writer=csv.DictWriter(raw,fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(items)
        save(name+'.csv',raw.getvalue().encode('utf-8-sig'))
    report['inputs']={p.name:ev.sha(p) for p in [Path(__file__),dest/'remaining.csv',dest/'hands_on.csv']}
    save('index.json',(json.dumps(report,ensure_ascii=False,indent=2,sort_keys=True)+'\n').encode())
    print(report['by_next'],report['signed'],ev.sha(dest/'index.json'))


if __name__=='__main__':main()
