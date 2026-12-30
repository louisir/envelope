"""Validate independent four-end runs, retained evidence and precise coverage deltas."""
import csv
import json
import sys
from collections import Counter
from importlib import import_module
from pathlib import Path

from p0_ledger import ROOT, BASE, VERSIONS, DIGESTS, deadlines, check, ev, sha

THIS=ROOT/'artifacts/acceptance/Continue-20261230-0838'
PRIOR=BASE/'group-ledger/index.json'
V9=BASE/'v9'
BATCH=[
    ('r30_switch_1','switchtrust',300401),
    ('r30_ballot_1','ballot',300403),
    ('r30_vault_1','vaultdeny',300404),
    ('r30_containers_1','containers',300405),
    ('r30_read_2','readscope',300406),
    ('r30_leave_2','departure',300409),
    ('capacity/r30_retained_1','retained',300408),
]
V10=THIS/'v10'
V11=THIS/'v11'
V12=THIS/'v12'
MOBILE=[
    ('r30_fromphone_3','paced',300424),
    ('r30_fromwin_3','paced',300425),
    ('r30_pressure_2','pressure',300427),
    ('r30_mutate_2','mutate',300429),
    ('r30_load_2','phone_load',300430),
    ('r30_switch_2','switchtrust',300431),
    ('r30_containers_2','containers',300432),
    ('r30_rollback_2','rollback',300433),
    ('r30_ballot_2','ballot',300434),
    ('r30_leave_3','departure',300435),
    ('r30_read_3','readscope',300436),
    ('r30_long_2','longtext',300437),
    ('r30_files_2','filenames',300438),
    ('r30_budget_2','groupbudget',300439),
    ('r30_cards_2','cards',300440),
    ('r30_vault_2','vaultdeny',300441),
    ('r30_cold_2','catchup',300442),
    ('r30_retained_2','retained',300443),
]
MOBILE_SHA='41ca965cb84a5c6d5ea5b8991a9a0c142c9c400fd30ad2cdc7ace352f29b0847'
PERFORMANCE=[
    ('r30_cold_1','catchup',300421),
    ('r30_pressure_1','pressure',300422),
]
PERFORMANCE_SHA='7cc1d58234b40f5248ff8f4718196886e32e463bc3c3997312f826887b750360'
CURRENT=[
    ('r30_rollback_1','rollback',300411),
    ('r30_files_1','filenames',300412),
    ('r30_long_1','longtext',300413),
    ('r30_cards_1','cards',300414),
    ('r30_budget_1','groupbudget',300415),
    ('r30_fromphone_1','lagged',300416),
    ('r30_fromwin_1','lagged',300417),
]
CURRENT_SHA='900d045bb8734e5b8bf10dc3b5c424b027aa7667948d5eb6c313b8195b25412b'
LOCAL_SHA='20b0da7aeaa4171c97560d401a189f5c40b56c0465625841dcfcfc7072b0c19c'
ADDITIONAL={
    V12/'isolated-ha.log':('41eb8cc0193324e50ec8f22c59ba665775ea00935f8f5d67c825607e54d177db','test result: ok. 9 passed; 0 failed'),
    ROOT/'tests/stage1_windows/finish/phone_load_recheck.py':('6a9eca414aa54f44375d6305e4fae837036f3c846f2f4c38ec677311ef424816','unexpected transport response'),
    ROOT/'tests/stage1_windows/finish/mutate_recheck.py':('4f66352acc60d868ffb306dff61ded69983a28f2b787c8985936767f0dd9da64','wire_hash'),
    V12/'flutter-full.log':('b1f43da888a8152c42b61b5e4251db78d4a784979b53c3b223c94669697727c3','+469: All tests passed!'),
    ROOT/'apps/envelope_app/test/android_relay_ha_client_test.dart':('9255785ddc723d710470d0c5a8fde30d0523f6b784d09f6377b9a3838c674351','without reading a stalled body'),
    ROOT/'apps/envelope_windows/Envelope.Windows.Tests/HaProtocolVerification.cs':('5ae515e0272ecdd7a36ae652a2f0edc32eb5c35fcdb0cc4b88af89446d9626e4','cooldown spans roster requests only'),
    ROOT/'apps/envelope_windows/Envelope.Windows.Tests/MultiDeviceAccountVerification.cs':('56e19c75c159a8fb2c756a8ffc5f0d9a09cdc17263286875f12570ad79ce6dc9','a receipt continuation never crosses a device'),
    V11/'quota.log':('90ffdcf16375dce605580b80b4133321cf03b01b837bf58fadd14def43fa463e','test result: ok. 1 passed; 0 failed'),
    V11/'windows-full.log':('a924931bf52a27986c8790fb505472ebaae5e4322c6d89f67f05fa2808cdd933','Networking protocol verification'),
    V11/'flutter-full.log':('df53de15e7512e7745f8f377cb50eac49246aa6f420f2d449a11c2352f09fc09','+469: All tests passed!'),
    V10/'rust-full-core.log':('c0477f1f2e1b0dd7918179073e634a814b0f66d72ec9ee61c23aa37b670b6ea9','39 passed; 0 failed'),
    V10/'rust-full-legacy.log':('dad351a534ba2be79a7fd2f09598193a802b22db1d9d2e3d0e0d997abf9d70c3','18 passed; 0 failed'),
    V10/'cache.log':('e295de691652f878a620c282c4d4e3eedd3f9de6e3bdfdcea0566906ba8f2339','+17: All tests passed!'),
    ROOT/'apps/envelope_app/test/android_db_reliability_integration_test.dart':('a0427f167d90ee3a9a385882f20b253e9426913aeb22e028ecab22f2d235aa78','cache deletion markers'),
}
LOCAL={
    'FILE-08_A':'宿主数据库回读删除标记，验证无关下载记录保留。未清理手机上的系统文件。',
    'OFF-03_A-W':'单设备各自边界检查。Windows 单机流式往返及旧单体 12 MiB，Android 读取器 32 MiB。未跨端传送。',
    'OFF-03_W-A':'Windows 本机密封、拆封到 1 GiB。Android 旧单体已知和未知长度边界，未跨端传送。',
    'FILE-08_W':'Windows 单设备收件和密封缓存清理后，回读持久状态、备份和其他文件，实际界面另验。',
    'OFF-07_W':'Windows 单设备密封时源文件变更，导入中取消，无残留。原始流程重试成功，盘满另验。',
    'UX-06_W':'Windows 单设备 64、256、1024 MiB 离线流的进程峰值工作集、CPU 时间、密文大小及耗时。只计本机。',
    'NET-09_A':'Flutter 队列元数据规则测试覆盖五种限制的上下界。没有填满真实设备队列。',
    'NET-09_W':'Windows 初始化裁剪及固定时钟元数据测试覆盖五种限制的上下界，实际大队列另验。',
    'SEC-10_A':'核对关于页源文案和 APK 内嵌手册，明确审计、备份范围及多设备约束，实际界面另验。',
    'SEC-10_W':'核对关于页资源和 Windows 手册，明确审计、备份范围及多设备约束，实际界面另验。',
}
NOTES={
    'NET-10':('paced','手机和 Windows 逐个改用带延迟与 503 的独立实验入口，重启恢复正常入口后按原编号收信。未切换网卡、蜂窝网或整机睡眠，完整 N5 另验。'),
    'OPS-02':('pressure','四端各一次实际处理测试入口返回的 429，保持操作号、正文不变，核对新随机数、签收及恢复后再发。真实配额限额另由隔离中继测，非本批四端填满。'),
    'GRP-12':('groupbudget','两端调用单设备群文件估算器，边界内外各 1 字节。三类多设备群另发小文件，未用真实大文件触发总上限。'),
    'OPS-01':('lagged','双向发送，四端分别遇到 10 秒以上的测试查询故障和注入 503，恢复后核对原始 ID。停服与 DNS 另验。'),
    'MD-25':('lagged','测试查询响应延迟 200 ms 并返回 503，保留 Retry-After 和实际次数。未改变系统网络，未覆盖全量 N4。'),
    'NET-05':('rollback','LG、Motorola 各升级两个加密测试副本，模拟私聊和群控制写入中断，核对待补收、无提前签收和重启恢复。旧结构由当前库构造。'),
    'MSG-02':('longtext','四端拒绝纯空白输入，连续收发含 4095、4096、4097、32768 字节正文，核对完整原文。实际输入控件上限与连点另验。'),
    'FILE-05':('filenames','核对中英文、空格、重名、长文件名和 Android 选择器提供的危险名称，经四端重启核对保存内容和文件标识。系统下载目录另验。'),
    'CON-06':('cards','四端分别删除和重加。对方账户离线，重启确认删除只同步同账户关联端。单设备尽力通知与界面取消另验。'),
    'SEC-09':('cards','四端各两轮边界预览和合法输入，拒绝 32 个格式错误的样本，状态保持。资源曲线和其他导入入口另验。'),
    'GRP-03':('switchtrust','LG、Windows 建验证群，局部信任切换前后核对文字、文件和两种离线密封收件集合。'),
    'GRP-04':('switchtrust','清空信任后拒绝发送，重启仍拒绝，重新信任另一成员后可发。提示与显示另验。'),
    'GRP-05':('ballot','初始成员接受邀请激活，后加成员须背书通过。'),
    'GRP-06':('ballot','两个创建平台的 3、4、5 人分别在 2、3、3 票时激活新成员。同账户关联端重复、自背书及非活跃尝试被拒。'),
    'NET-06':('vaultdeny','实机临时库目录仅拒绝创建文件，存储拒绝时旧库逐文件摘要不变。恢复原 ACL 后重启和收发正常，界面另验。'),
    'OFF-04':('containers','四向密封文件和文字，截断、未知格式、错收件人和重启重放均被拒，未覆盖全部输入。'),
    'REC-02':('containers','两类管理端对错账户、错恢复词、未知格式、文件截断均保留既有记录，随后导入正确历史。'),
    'REC-03':('containers','多设备历史 v1 实际导出、导入与未知格式拒绝。单设备 v1、v2 兼容另验。'),
    'MSG-01':('readscope','四端中英文、多行和组合表情原文、方向、对端及跨端逻辑编号一致。实际界面另验。'),
    'MSG-05':('readscope','两会话跨重启验证，只标记选中会话，关联端同步。角标和界面另验。'),
    'GRP-10':('departure','六个组合各新建两个群，核对含待定成员时继续、人数不足时解散及群主退出。界面与提示另验。'),
    'NET-02':('retained','四端各发 100 条，全部退出满 30 分钟再依次启动，旧待签收 ID 和独立收件集合逐端核对。与单接收端 N3 另计。'),
}


def verify(lib,write=False):
    check(sha(PRIOR)=='1e95cdaf97ba5e0cf576cce58e62d5983faa0300f351545fb81e89f873b0b8a4','prior')
    from local_1230 import check_local
    local=ev.read(V10/'local-proof.json')
    check(sha(V10/'local-proof.json')==LOCAL_SHA and all(local[k]==v for k,v in check_local().items()),'offline')
    for path,(digest,marker) in ADDITIONAL.items():
        check(sha(path)==digest and marker in path.read_text('utf8'),'host proof '+path.name)
    marker_proof=ev.read(V12/'markers.json')
    from marker_1230 import scan
    check(sha(V12/'markers.json')=='aff74bedf8765d5dd1003f341bdbb90a89c08c711d813068302b78b67cc1e50f'
          and marker_proof==scan(),'markers')
    data=ev.read(PRIOR)
    existing=[VERSIONS[p['version']]/name for name,p in data['p0_proofs'].items()]
    existing.extend(BASE/p['path'] for p in data['capacity_batches'].values())
    ids={i for d in existing for i in ev.read(d/'audit.json')['ids']}
    check(len(ids)==11646,'prior IDs')
    retention={}
    audits={}
    http=Counter()
    vms=set()
    for tag,script,vm in BATCH+CURRENT+PERFORMANCE+MOBILE:
        mobile=(tag,script,vm) in MOBILE
        latest=(tag,script,vm) in PERFORMANCE
        new=(tag,script,vm) in CURRENT
        folder=(V12 if mobile else V11 if latest else V10 if new else V9)/tag
        manifest=folder.parent/'freeze.json'
        expected=('e712e8eda5b608ab6d3d858c665da17536bfe3613b79d32dc069f12737fc103a'
                  if folder.parent==V9/'capacity' else DIGESTS['v9'])
        if latest:expected=PERFORMANCE_SHA
        if mobile:expected=MOBILE_SHA
        if new:expected=CURRENT_SHA
        check(sha(manifest)==expected and vm not in vms,'manifest or VM')
        vms.add(vm)
        c=ev.read(folder/'candidate.json')
        if latest or mobile:
            check(c['frozen']['files']==ev.read(V11/'freeze.json')['files'] and
                  c['frozen']['files']['Envelope.Windows.Core.dll']=='ed5957e629d80d69120fd9c3f32367b7a65c6303f810ff26957bf17375984d44','windows build')
            check({d:i['api'] for d,i in c['platforms'].items()}=={'U-A':30,'V-A':31},'phones')
        if new:
            check(c['frozen']['files']['Envelope.Windows.Core.dll']==local['core'] and
                  c['frozen']['apk']==local['apk'],'local and device builds')
        check(c['frozen']==ev.read(manifest) and c['vm']==vm and c['scenario']==script and not c['probe'],'candidate')
        for path,value in {**c['frozen']['source'],**c['extra']}.items():
            source=ROOT/path
            if not mobile and (THIS/'before-v12'/path).exists():source=THIS/'before-v12'/path
            if not mobile and not latest and (THIS/'before-v11'/path).exists():source=THIS/'before-v11'/path
            if not mobile and not new and not latest and (THIS/'before-v10'/path).exists():source=THIS/'before-v10'/path
            check(sha(source)==value,'input '+path)
        check(c['frozen']['files']['envelope_ffi.dll']==sha(lib),'native')
        r=ev.read(folder/'verified.json')
        reviewer={'r30_mutate_2':'mutate_recheck','r30_load_2':'phone_load_recheck'}.get(tag,script+'_review')
        verify_case=import_module(reviewer).verify
        check(r==json.loads(json.dumps(verify_case(folder,lib))) and r['real'] and
              r['scenario']==script and not r['formal_case_passed'] and
              set(r['replicas'])=={'S1','S2'} and r['trace']==sha(folder/'trace.jsonl'),'replay')
        if mobile and script in ('paced','pressure'):
            # Require proof that the product HTTP path saw the header.
            events=[ev.loads(line) for line in (folder/'trace.jsonl').read_text('utf8').splitlines()]
            code,delay=(503,'2') if script=='paced' else (429,'1')
            actual=[e for e in events if e['role'] in ('U-A','V-A') and e['data'].get('status')==code]
            expected=({'V-A'} if 'fromphone' in tag else {'U-A'}) if script=='paced' else {'U-A','V-A'}
            check({e['role'] for e in actual}==expected and
                  all(e['data'].get('retry_header')==delay for e in actual),'missing mobile HTTP header')
        if script=='retained':
            trace=[ev.loads(line) for line in (folder/'trace.jsonl').read_text('utf8').splitlines()]
            counts={}
            for d in ('U-W','V-W','U-A','V-A'):
                pages=[e['data'] for e in trace if e['role']=='drain' and e['data']['actor']==d]
                counts[d]=sum(z['duplicates'] for z in pages)
                syncs=[e['data']['reply']['sync'] for e in trace if e['role']==d and
                       e['case']=='resume-'+d and 'sync' in e['data'].get('reply',{})]
                check(len(syncs)==len(pages) and
                      sum(z.get('Acknowledged',z.get('acked')) for z in syncs)==300,'receipt totals')
                if mobile and d.endswith('-W'):
                    flags=[z['Pulled']==0 and z['Acknowledged']>0 for z in syncs]
                    check(not flags[0] and any(flags) and not any(x and y for x,y in zip(flags,flags[1:])),'bounded continuation')
            retention[tag]=counts
        current=ev.read(folder/'audit.json')['ids']
        check(len(current)==len(set(current))==r['signed'] and ids.isdisjoint(current),'duplicate ID')
        ids.update(current)
        deadlines(folder,len(current))
        http.update(r['statuses'])
        audits[tag]=dict(version='v12' if mobile else 'v11' if latest else 'v10' if new else 'v9',vm=vm,result=r,proof=sha(folder/'verified.json'),candidate=sha(folder/'candidate.json'))
        print(tag,len(current),flush=True)
    injected=sum(a['result'].get('fixture_503',0) for a in audits.values())
    check(http['503']==injected and all(int(k)<500 or k=='503' for k in http),'unexpected 5xx')
    updated=[]
    for row in data['instances']:
        if row['case_id'] in ('SEC-03','SEC-04'):
            note='v12 测试中继 6 个数据库和配套日志、WAL 等共 60 个文件未命中 4 个正文和 17 个文件内容标记。未捕获全部链路或覆盖所有客户端、密钥、诊断与篡改场景。'
        elif row['case_id']=='MD-20':
            note='保留原拒绝和故障证据。续测数据库写入中断和设备名单 503，重启后原编号收敛。多页坏项矩阵未齐。'
        elif row['case_id']=='MD-34':
            note='两副本逐条七天期限核对，双平台重试及服务端隔离配额回归。未实等七天，正式切主和自然到期另验。'
        elif row['instance']=='OFF-07_A' and any(p['result']['scenario']=='mutate' for p in audits.values()):
            note='双手机密封源在读取间增长、等长改写、缩短均拒绝，无部分文件或历史。重试后跨端打开并拒绝重放。系统盘满和实际选择器另验。'
        elif row['instance']=='UX-06_A' and any(p['result']['scenario']=='phone_load' for p in audits.values()):
            note='两部手机接收 64 MiB 在线分片文件，记录专用进程 CPU 秒、采样 RSS、数据卷余量及用时。1 GiB 单设备离线流和完整峰值另验。'
        elif row['instance'] in LOCAL:
            note=LOCAL[row['instance']]
        elif row['case_id'] in NOTES:
            script,note=NOTES[row['case_id']]
            if not any(p['result']['scenario']==script for p in audits.values()):continue
            if script in ('lagged','paced') and sum(p['result']['scenario']==script for p in audits.values())!=2:continue
        elif row['case_id']=='CON-04':
            # The server has no platform or transport direction.
            row['note']='服务端已测介绍会话期限和重复回传。未覆盖本方向单设备二维码、指纹确认和互加，状态保持。'
            row['evidence']=(row['evidence']+' 续测四').strip()
            continue
        else:continue
        check(row['scope'] in ('部分','未测') and not row['formal_case_passed'],'prior case')
        row.update(note=note,evidence=(row['evidence']+' 续测四').strip(),scope='部分')
        updated.append(row['instance'])
    data['references']['续测四']='validation/CONTINUE-20261230.md'
    data.update(counts=dict(Counter(i['scope'] for i in data['instances'])),
                priorities={p:dict(Counter(i['scope'] for i in data['instances'] if i['priority']==p)) for p in data['priorities']},
                continuation=dict(source=sha(PRIOR),local=LOCAL_SHA,marker_proof=marker_proof,injected=injected,proofs=audits,updated=updated,script=sha(Path(__file__)),
                                  additional={str(p.relative_to(ROOT)):h for p,(h,_) in ADDITIONAL.items()},signed=len(ids)-11646,http=dict(http)))
    by_version={v:dict(batches=sum(a['version']==v for a in audits.values()),
                    signed=sum(a['result']['signed'] for a in audits.values() if a['version']==v))
                for v in ['v9','v10','v11','v12']}
    check(len(data['instances'])==len({r['instance'] for r in data['instances']})==406,'instance set')
    data['continuation']['versions']=by_version
    data['continuation']['retained_repeat']=retention
    print('fresh',len(ids)-11646,dict(http),data['counts'])
    print('batches',by_version)
    target=THIS/'ledger'
    if write:
        target.mkdir(exist_ok=False)
        (target/'index.json').write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n','utf8')
        with (target/'instances.csv').open('x',encoding='utf-8-sig',newline='') as f:
            writer=csv.DictWriter(f,fieldnames=list(data['instances'][0]))
            writer.writeheader()
            writer.writerows(data['instances'])
        handoff=sorted((x for x in data['instances'] if x['scope'] in ('未测','阻塞')),
                       key=lambda x:(x['priority'],x['instance']))
        with (target/'required.csv').open('x',encoding='utf-8-sig',newline='') as f:
            writer=csv.writer(f)
            writer.writerow(['优先级','实例','状态','验证操作','说明','规范','实测记录（待填）'])
            for x in handoff:
                writer.writerow([x[k] for k in ('priority','instance','scope','title','note','specification')]+[''])
    if target.exists():
        check(ev.read(target/'index.json')==data,'ledger replay')
        with (target/'instances.csv').open(encoding='utf-8-sig',newline='') as f:
            check(list(csv.DictReader(f))==[{k:str(v) for k,v in x.items()} for x in data['instances']],'csv replay')
        with (target/'required.csv').open(encoding='utf-8-sig',newline='') as f:
            rows=list(csv.reader(f))[1:]
            expected=sorted((x for x in data['instances'] if x['scope'] in ('未测','阻塞')),
                            key=lambda x:(x['priority'],x['instance']))
            check(rows==[[x[k] for k in ('priority','instance','scope','title','note','specification')]+['']
                         for x in expected],'handoff replay')


if __name__=='__main__':verify(Path(sys.argv[1]),'--write' in sys.argv)

