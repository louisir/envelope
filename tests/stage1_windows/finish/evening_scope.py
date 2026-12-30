"""Append evidence to the 305 prior partial or blocked rows without rewriting the baseline."""
import csv
from pathlib import Path
from collections import Counter
import io
import json
import sys

folder = Path(__file__).resolve().parents[3]/'artifacts/acceptance/Recovery-20261230-1657/review'
evidence = json.loads((folder/'evening.json').read_text('utf8'))
if (evidence['total']!=19106+evidence['evening'] or
        {v['scenario'] for v in evidence['runs'].values()}!={'invite_late','offline_book','declines'} or
        not all(v['real'] for v in evidence['runs'].values())):
    raise ValueError('incomplete evidence')
with (folder/'remaining.csv').open(encoding='utf-8-sig') as f:
    items = list(csv.DictReader(f))
if len(items)!=305 or len({x['instance'] for x in items})!=305:
    raise ValueError('changed inventory')

# The formal scope and notes are preserved. Only classify the next step after the new checks.
coverage = {
    'OPS-01':'211 入库前繁忙按秒等待，重试后原消息和后续消息均送达',
    'MD-14':'211 四端各自首次提交遇忙，随后自动重试和反向新消息正常',
    'MD-16':'211、215、221 逐设备查延期、离线及终态，不提前算成功',
    'MD-25':'211、215、221 隔离故障后恢复，未切换系统网络',
    'NET-08':'215、221 真实积压控制按原编号继续处理',
    'FILE-04':'218 尾片、重复尾片、首片和完整文件四端核对',
    'GRP-02':'91 三人轮发，213、223 待接受和拒绝加入时仍不能发送或收到业务内容',
    'GRP-03':'172 本机信任切换，213、215、221、223 核对信任成员及实际受众',
    'GRP-05':'175 初始邀请和后续背书，221 新人接受后由原成员背书',
    'GRP-06':'175 两个平台按 3、4、5 人分别核对 2、3、3 票，221 复查后续邀请',
    'GRP-07':'215 非群主变更拒绝 18 次，验证群主变更后收敛',
    'GRP-08':'221 双向三类群连续改名换头像邀请，原成员和新候选均拿到完整事件',
    'GRP-09':'213 移除前后群流、文字、文件，旧包和重放拒绝',
    'GRP-12':'180 四端估算及小文件，Windows 单设备真实文件估算恰达边界和超出 1 字节拒绝',
    'GRP-13':'91、P0 容量批次，三类群双向 3、10、20 人，辅助成员用本机独立账户',
    'CON-06':'181 对方离线，222 同账户另一端离线后的地址簿恢复',
    'MD-02':'479 Flutter，33 个 Windows 标记，10 个隔离 HA，附专项',
    'MD-03':'211 至 223 已完成的实验批次验证实际四端通路',
    'MD-07':'123 配对异常及后续正常通信，离线补充证书时间边界',
    'MD-10':'127、128 八设备上限，隔离 HA 两管理员真实并发后刷新合并',
    'MD-11':'220 两端分别从 101 人删除至 100 人，联系人、旧历史和后续通信',
    'MD-12':'222 四端轮换改备注、同伴离线增改删、重开、重加和通信，未直接导出逻辑时钟',
    'MD-13':'两端工程回归覆盖并发顺序、旧版本、同版本冲突回滚和后续合法重加',
    'MD-19':'跨账户复用逻辑编号有工程证据，218 分片重复和乱序',
    'MD-26':'126 名单回滚，原生回归补齐授权和名单有效期边界',
    'MD-27':'216 撤销两台旧端并复查新端通信，隔离 HA 复核积压投递和路由撤销',
    'MD-35':'SQLite 限页失败恢复，4 MiB 事件及 256 条延期边界，未填满整机磁盘',
    'MSG-05':'217 两个会话的四次针对性更新和重启',
    'OFF-03':'191、193、197 双向 64 MiB、256 MiB、1 GiB，系统文件选择另验',
    'OFF-04':'173 错误输入及恢复，219 多设备旧格式隔离',
    'OFF-05':'213、223 三类群密封文本和文件，核对合法成员及非收件方',
    'OFF-06':'172 信任切换，213 移除前后群流，223 拒绝入群后密封件隔离',
    'SEC-03':'晚间 11 批隔离中继的已知文本和附件标记单列。实际诊断导出仍需验证',
    'SEC-04':'晚间 11 批隔离中继留存文件单列。未覆盖全部通信链路',
    'OFF-07':'Windows 源文件变化、取消和重试已有工程证据',
    'REC-01':'216 双向独立新目录恢复后核对群和新通信',
    'REC-03':'主机执行 v1 / v2 双向兼容与未知版本拒绝',
    'REC-05':'216 新目录恢复、旧设备撤销及后续通信',
    'NET-09':'双平台主机存储 1000、256、12 MiB、64 MiB 临界值，时间用测试时钟',
    'REL-05':'旧版真实库升级重开，Windows 旧待发本地 TCP 投递，Android 主机 SQLite',
}
coverage['MSG-08_W']='Windows 回环直连、邮箱导入接口和离线文件重复导入，重载时已读与签收不变'
focus = {
    'CON-06':'核对单设备尽力通知与取消删除',
    'GRP-02':'核对正式客户端的待加入、拒绝及群父状态提示',
    'GRP-03':'用界面核对发送者本机信任变化和逐人提示',
    'GRP-05':'核对初始邀请和后加成员的界面解释',
    'GRP-06':'核对正式界面计票、门槛和席位变化',
    'GRP-07':'核对身份拒绝矩阵、无副作用及界面提示',
    'GRP-08':'目视核对恢复过程是否闪回旧状态',
    'GRP-09':'核对尚未更新名单的发送端风险和撤销提示',
    'GRP-12':'Android 正式客户端、真实暂存写入和提示',
    'GRP-13':'正式界面核对群父消息及同一候选容量验收',
    'MD-07':'审批人确认界面、取消和剩余格式组合',
    'MD-09':'本人授权和本机凭据隔离检查',
    'MD-10':'在正式审批界面核对冲突刷新和拒绝提示',
    'MD-11':'实际导入入口、联系人快照和历史提示',
    'MD-12':'真人操作及同次抓取逻辑修订号',
    'MD-13':'用实际界面触发并发，核对冲突结果',
    'MD-19':'统一候选核对乱序、跨账户与可见状态',
    'MD-26':'统一候选全量名单与时间边界联验',
    'MD-27':'审批界面、切主及四类在途操作的完整联验',
    'MSG-04':'核对状态文案与逐目标状态',
    'MSG-08':'Android 和实际跨机直连、邮箱及离线入口联验',
    'NET-11':'正式信任清单、真实节点及拒绝后的提示',
    'OFF-04':'剩余格式与正式文件入口拒绝提示',
    'OFF-05':'正式文件选择、逐成员拆封及提示',
    'OFF-06':'统一候选核对信任变更和过期提示',
    'OFF-07':'受限空间、外部选择器和应用被系统终止后的重试',
    'REC-01':'不同实机、真实备份设置及恢复入口',
    'REC-05':'真实迁移向导、旧端停止和路由重发',
    'REC-06':'迁移说明、旧端再启动和冲突时的前台提示',
    'SEC-03':'客户端诊断导出和各平台临时文件',
    'SEC-04':'完整受控链路留证、业务拒绝和用户提示',
    'SEC-05':'不同群的控制事件隔离及完整输入矩阵',
    'SEC-09':'正式导入入口及资源曲线',
    'REL-05':'正式安装包覆盖升级及首次启动',
    'NET-09':'自然七天保留窗口和系统诊断',
    'REC-03':'正式备份选择器和结果提示',
    'REC-04':'到期、保留数及真实受限输出卷',
    'MD-31':'同一发布候选、真实产品入口、双平台完整联验',
    'MD-35':'专用受限卷、系统存储和恢复提示',
    'MD-36':'冻结候选、前台观测及统一规模性能',
}
areas = {'ordinary':'213、215、221、223','verified':'213、215、221、223','consensus':'213、215、221、223',
         'file':'218','read':'217','archive':'216','restore':'216','offline':'213、223','legacy':'219'}
counts = Counter()
for row in items:
    key = row['instance'].split('_')[0]
    extra = coverage.get(key,'')
    if key=='MD-31':
        case = row['instance'].split('_')[-1]
        if case in areas:
            extra = '对应专项票号 '+areas[case]+'，以分场景证据为限'
    if key=='MSG-08':
        extra = coverage.get(row['instance'],'')
    row['追加证据'] = extra
    row['后续复核'] = focus.get(key,row['decision'])
    row['处理方式'] = row['next']
    if key in {'GRP-02','GRP-03','GRP-05','GRP-06','GRP-08','MD-10','MD-11','MD-12','MD-13',
               'CON-06','MSG-04','OFF-05','REC-03'}:
        row['处理方式']='需真人操作'
    if key in {'NET-11','OFF-07','REC-01','REC-05','REC-06','MD-19','MD-26','OFF-06'}:
        row['处理方式']='需环境或外部入口'
    counts[row['处理方式']]+=1
for name,rows in [('updated',items),('interactive',[r for r in items if r['处理方式']=='需真人操作'])]:
    buf = io.StringIO(newline='')
    w = csv.DictWriter(buf,fieldnames=list(items[0]))
    w.writeheader()
    w.writerows(rows)
    path = folder/('evening-'+name+'.csv')
    content = buf.getvalue().encode('utf-8-sig')
    if '--write' in sys.argv:
        with path.open('xb') as f:
            f.write(content)
    if path.read_bytes()!=content:
        raise ValueError('changed report')
print(dict(counts),sum(bool(x['追加证据']) for x in items))

