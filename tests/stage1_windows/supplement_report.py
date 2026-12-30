"""Read the sealed 13:08 index, replay supplemental runs, and derive a new report."""
from collections import Counter
from pathlib import Path
import csv
import json
import sys
from check_supplement import M,verify,review,ev

ROOT=M.parents[1]
BASE=ROOT/'artifacts/acceptance'
OLD=BASE/'P0-20261230-0403'
HERE=BASE/'Continue-20261230-0838'
targets={'v7':BASE/'Finish-20261229-2039/v7','v8':OLD,'v9':OLD/'v9','ops':OLD/'v9/ops',
         'v10':HERE/'v10','v11':HERE/'v11','v12':HERE/'v12'}
prior=HERE/'ledger/index.json'
digest='178295ca250adf6037faa9f730029d4cffd82e3ca2635df777333dfe854cf437'


def need(condition,name):
    if not condition:raise ValueError(name)


def load_ids(data):
    seen=set()
    for group in [data['p0_proofs'],data['capacity_batches'],data['continuation']['proofs']]:
        for key,p in group.items():
            folder=OLD/p['path'] if 'path' in p else targets[p['version']]/key
            ids=ev.read(folder/'audit.json')['ids']
            need(len(ids)==len(set(ids))==p.get('result',p)['signed'] and seen.isdisjoint(ids),'old identifiers')
            seen.update(ids)
    need(len(seen)==11646+7300,'prior batches')
    return seen


def main(library,folders,write):
    need(ev.sha(prior)==digest,'index')
    data=ev.read(prior)
    need(ev.sha(M/'finish/rollup_1230.py')==data['continuation']['script'],'historical reviewer')
    need(ev.sha(HERE/'before-v13/apps/envelope_app/lib/main.dart')==
         ev.read(HERE/'v12/freeze.json')['source'][r'apps\envelope_app\lib\main.dart'],'archive')
    seen=load_ids(data)
    batches={}
    stream=[]
    for folder in folders:
        need(folder.resolve().is_relative_to(HERE) and folder.name not in batches,'folder')
        report=verify.check(folder,library,review)
        need(seen.isdisjoint(report['ids']),'reused identifiers')
        seen.update(report['ids'])
        report['path']=str(folder.relative_to(HERE))
        batches[folder.name]=report
        stream.extend(report.get('streams',[]))
    need(len(batches)==5 and len(stream)==6 and sum('pairs' in b for b in batches.values())==1
         and sum(b.get('replaced',0) for b in batches.values())==4,'inventory')
    need(Counter((p['sender'][-1],p['target'][-1],p['mib']) for p in stream)==
         Counter((a,b,n) for a,b in [('A','W'),('W','A')] for n in (64,256,1024)),'scale and direction')
    need(len({p['seal']['contentSha'] for p in stream})==len({p['seal']['id'] for p in stream})==6,'distinct media')
    tests=HERE/'stream2/flutter-full.log'
    desktop=HERE/'v11/windows-full.log'
    need('+472: All tests passed!' in tests.read_text('utf8') and
         'Durable delivery, mailbox poison, and scoped transfer verification' in desktop.read_text('utf8'),'regressions')
    db=ROOT/'apps/envelope_app/test/android_multi_device_db_test.dart'
    win=ROOT/'apps/envelope_windows/Envelope.Windows.Tests/DeliveryReliabilityVerification.cs'
    need('identity cleanup removes pending sends, messages and unsent results on reopen' in tests.read_text('utf8')
         and 'confirmed replacement does not carry old pending work' in win.read_text('utf8'),'identity tests')
    rows=data['instances']
    for x in rows:
        name=x['case_id']
        if name=='ID-04':
            note=('Windows 实机和虚拟机保留旧待发，拒绝未确认替换，确认后重启检查旧队列和历史为空。正式界面和授权操作另验。' if x['instance'].endswith('_W')
                else '两部手机用独立测试密钥库模拟取消与确认。重启后旧待发、结果和消息清空。正式界面和生产密钥库另验。')
        elif name=='CON-04':
            note='四端独立身份互加、回传中断后重试、过期拒绝及重复响应拒绝，重启核对联系人并传送附件。扫码和本人指纹确认另验。'
        elif name=='OFF-03':
            note='单设备 Android 与 Windows 双向 64、256、1024 MiB 流式密封，原文与密封件分别对账。旧单体边界为分端专项，正式选择器另验。'
        elif name=='UX-06':
            note=x['note'].replace('1 GiB 单设备离线流和完整峰值另验。','')+' 单设备跨端离线流到 1 GiB，含耗时、内存及手机资源采样。正式界面及完整资源指标待验。'
        else:continue
        need(x['scope'] in ('未测','部分') and not x['formal_case_passed'],'coverage')
        x.update(note=note,scope='部分',evidence=x['evidence']+' 续测五')
    inputs=[M/'check_supplement.py',M/'retain_observations.py',Path(__file__),tests,desktop,db,win,
            ROOT/'apps/envelope_app/lib/main.dart',ROOT/'apps/envelope_app/lib/android_intro_reply.dart',
            ROOT/'apps/envelope_app/test/android_intro_reply_test.dart']
    report=dict(prior=digest,additional_signed=len(seen)-18946,batches=batches,formal_case_passed=False,
                first_stage_passed=False,counts=dict(Counter(x['scope'] for x in rows)),
                references={'续测五':'validation/STREAM-20261230.md'},
                priorities={p:dict(Counter(x['scope'] for x in rows if x['priority']==p)) for p in data['priorities']},
                inputs={str(f.relative_to(ROOT)):ev.sha(f) for f in inputs},instances=rows)
    dest=HERE/'supplement'
    if write:
        dest.mkdir()
        (dest/'index.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n','utf8')
    need(ev.read(dest/'index.json')==json.loads(json.dumps(report)),'replay')
    for title,items in [('instances',rows),('remaining',[x for x in rows if x['scope'] in ('部分','未测','阻塞')])]:
        path=dest/(title+'.csv')
        if write:
            with path.open('x',encoding='utf-8-sig',newline='') as f:
                w=csv.DictWriter(f,fieldnames=list(rows[0]))
                w.writeheader()
                w.writerows(items)
        with path.open(encoding='utf-8-sig',newline='') as f:
            need(list(csv.DictReader(f))==[{k:str(v) for k,v in x.items()} for x in items],'csv')
    owner=[]
    for x in rows:
        name=x['case_id']
        if x['scope']=='阻塞':
            if name in ('REL-02','REL-05','MD-04'):group='正式安装或旧版升级环境'
            elif name=='EXT-08':group='YourTurn 实际入口'
            elif name=='UX-08':group='首次使用者'
            elif name in ('ID-05','ID-06','ID-07','ID-08','REC-08','SEC-08','EXT-05'):group='系统认证或权限'
            else:group='本人界面操作'
        elif name in ('CON-04','ID-04'):group='本人确认与指纹核对' if name=='CON-04' else '本人身份替换确认'
        else:continue
        owner.append([x['priority'],group,x['instance'],x['scope'],x['title'],x['note'],x['specification'],''])
    owner.sort()
    need(len(owner)==55,'handoff scope')
    path=dest/'interaction.csv'
    if write:
        with path.open('x',encoding='utf-8-sig',newline='') as f:
            writer=csv.writer(f)
            writer.writerow(['优先级','所需条件','实例','已有覆盖','现场步骤','说明','规范','现场结果（待填）'])
            writer.writerows(owner)
    with path.open(encoding='utf-8-sig',newline='') as f:
        need(list(csv.reader(f))[1:]==owner,'handoff')
    print(report['additional_signed'],report['counts'],report['priorities'],ev.sha(dest/'index.json'))


if __name__=='__main__':
    main(Path(sys.argv[1]),[Path(a) for a in sys.argv[2:] if a!='--write'],'--write' in sys.argv)

