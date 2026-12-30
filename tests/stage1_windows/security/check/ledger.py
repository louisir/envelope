"""D7 scope ledger. Never promote historical samples to a release grade."""
from collections import Counter
import csv
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[4]
DOCS = ROOT / 'docs'
REF = {
    '前测': 'acceptance-7days.md',
    'D1单': 'validation/D1-20261225-NET01-LAN.md',
    'D1多': 'validation/D1-20261225-NET01-MULTI.md',
    'D1并': 'validation/D1-20261226-CONCURRENT.md',
    'D2': 'validation/D2-20261226-GROUPS.md',
    'D3': 'validation/D3-20261226-SYNC.md',
    'D4': 'validation/D4-20261228-SPECIAL.md',
    'D5单': 'validation/D5-20261229-FILES.md',
    'D5私': 'validation/D5-20261229-MULTIDEVICE.md',
    'D5群': 'validation/D5-20261229-ACCOUNT-GROUPS.md',
    'D6': 'validation/D6-20261229-PERFORMANCE.md',
    'D6追': 'validation/D6-20261229-SPECIAL.md',
    'D7': 'validation/D7-20261229-FINAL.md',
    '分期': 'acceptance-stages.md',
    '专项': 'multi-device-acceptance-plan.md',
}
RULES = {}


def mark(status, ids, evidence, note):
    for key in ids.split():
        if key in RULES:
            raise ValueError(key)
        RULES[key] = status, evidence, note


mark('第二阶段', 'REL-01 REL-03 REL-04 REL-06 REL-07 REL-08 MD-37 OPS-05 OPS-07 MD-40',
     '分期', '发行包、兼容性、交付材料及签署按正式阶段核实')
mark('第二阶段', 'MD-32 MD-33 NET-12 OPS-04 OPS-06 MD-38 MD-39',
     '分期', '独立故障域、连续稳定性和真实试点另验')
mark('第二阶段', ' '.join(f'HA-{i:02}' for i in range(1,25)), '分期', '隔离同机副本不能证明独立故障域主备演练')
mark('阻塞', 'REL-02 REL-05 MD-04', 'D7', '隔离安装有记录，缺正式首次启动、支持范围或升级基线')
mark('阻塞', 'ID-05 ID-06 ID-07 ID-08 REC-08 EXT-05 SEC-08', '分期', '须本人完成系统认证、授权或真实前台锁定流程')
mark('阻塞', 'EXT-01 EXT-02 EXT-03 EXT-04 EXT-06 EXT-07 EXT-08', '分期', '须系统文件关联、浏览器或真实外部入口')
mark('阻塞', 'UX-01 UX-02 UX-03 UX-04 UX-08 SEC-06 SEC-07 CON-02 MSG-07 FILE-06 FILE-07',
     '分期', '真人界面、系统权限或文件选择和外部查看器待实测')
mark('部分', 'ID-01 ID-02 MD-29', 'D3 D5私', '已建号和重新授权，缺正式引导及中断续办')
mark('部分', 'CON-01 CON-05 MD-11 MD-12', 'D3', '联系人快照和增删改已核对，导入方式、冲突或离线组合待测')
mark('部分', 'MSG-01 MSG-04 MSG-08 MD-16 MD-17', 'D1单 D1多 D1并 D3', '有文本、原件重投或签收样本，待核全输入、路径、状态展示和故障组合')
mark('部分', 'MSG-03 MD-14 MD-36', '前测 D6追', '有逐源和恢复样本，候选、方向和规模未统一')
mark('部分', 'MSG-06 UX-05', 'D6', '万条库打开、分页和冷启动样本达标，缺正式前台及统一候选')
mark('部分', 'FILE-01 OFF-01 OFF-02 OFF-04', 'D5单 D5私', '有私聊文件或密封样本，缺完整类型、导入方式或负例组合')
mark('部分', 'OFF-05 OFF-06', 'D5群', '三类群的密封与拒绝有样本，缺完整成员、信任与版本变更组合')
mark('部分', 'GRP-01 GRP-04 GRP-05 GRP-06 GRP-07 GRP-08 GRP-10', 'D2',
     '建群与权限部分场景已有证据，提示、人数边界、异常或离线变更按原条目补齐')
mark('部分', 'GRP-02 GRP-03 GRP-09', 'D2 D5群', '文本、文件和密封分候选，须覆盖同版成员变更与排除集合')
mark('部分', 'NET-02', '前测 D4 D6追', '有积压恢复样本，发送者重启和各方向独立组合待验')
mark('部分', 'NET-05', 'D7', '真机事务中断恢复，缺旧库升级及实际单聊和群控制写入中断')
mark('部分', 'NET-06', 'D7', '写入替换前中断和磁盘满注入，缺目录 ACL 拒写与用户提示')
mark('部分', 'REC-01 REC-02 REC-05', 'D5单 D5私 D5群', '不同归档格式和换机样本分开，未核齐迁移、回滚与路由组合')
mark('未实现', 'REC-04', 'D7', '多设备模式跳过自动备份。单设备到期、保留与磁盘满矩阵未验')
mark('部分', 'SEC-01 SEC-02 MD-30', 'D7', '加密存储正反例通过，正式身份存储、跨 Windows 用户或系统锁待核')
mark('部分', 'SEC-03 SEC-04', 'D7', '正文和异常标记检查有实测，文件、协议采集、全部诊断路径和异常样本未覆盖')
mark('部分', 'SEC-05', 'D3 D5私 D5群', '旧授权、错误收件人或损坏样本已拒，未核齐跨群和签名矩阵')
mark('部分', 'UX-07 MD-23 MD-24', 'D4 D7', '退出及恢复有证据，缺系统锁、节能或托盘和睡眠组合')
mark('部分', 'MD-01 MD-02 MD-03', 'D3 D5群 D6追 D7', '各批已按版本核验，未统一冻结全端最终版本、工程回归与部署配置')
mark('部分', 'MD-05 MD-06 MD-09 MD-27 MD-28', 'D3 D7', '绑定、拒绝或撤销重绑有样本。真人授权、在途操作和完整凭据隔离待核')
mark('部分', 'MD-35', 'D7', '客户端故障注入不可替代真实存储与服务容量矩阵')
mark('专项通过', 'MD-15 MD-18', 'D4', '后台通信专项通过，真人解锁、前台与完整自动调度另验。满载 503 风险保留')
mark('未测', 'CON-03 CON-04 CON-06 CON-07 ID-03 ID-04 MSG-02 MSG-05 FILE-02 FILE-03 FILE-04 FILE-05 FILE-08 '
     'OFF-03 OFF-07 GRP-11 GRP-12 GRP-13 NET-03 NET-04 NET-07 NET-08 NET-09 NET-10 NET-11 REC-03 REC-06 REC-07 '
     'SEC-09 SEC-10 UX-06 OPS-01 OPS-02 OPS-03 MD-07 MD-08 MD-10 MD-13 MD-19 MD-20 MD-21 MD-22 MD-25 MD-26 MD-34',
     '分期', '七天报告没有足以核销该独立场景的四端记录。宿主测试与相邻用例不折算')


def classify(instance, key):
    if instance.endswith('_N2'):
        return '暂缓', '分期', '移动网条件暂缺，第一阶段单列'
    if key == 'NET-01':
        ref = 'D1单' if '_single_' in instance else 'D1多 D1并'
        return '专项通过', ref, '对应选路方向和路径通过，40 项跨候选，未全量同版验收'
    if key == 'MD-31':
        ref = dict(ordinary='D5群', verified='D5群', consensus='D5群', file='D5私 D5群',
                   offline='D5私 D5群', read='D3', archive='D5私 D5群', restore='D5私 D5群',
                   p2p='D1多 D1并', legacy=None)[instance.rsplit('_', 1)[1]]
        if ref is None:
            return '未测', '专项', '缺该平台的旧协议隔离真机记录'
        return '部分', ref, '具备分版本专题样本，完整产品入口和同版本联验待核'
    if key == 'REC-01' and instance.endswith(('_A-A', '_W-W')):
        return '未测', 'D5私 D5群', '换机样本为跨平台，不映射到同平台组合'
    return RULES[key]


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def inventory(catalog):
    sys.path.insert(0, str(ROOT / 'scripts'))
    from acceptance_cases import make_plan
    if catalog != make_plan() or (len(catalog['cases']), len(catalog['instances'])) != (176,406):
        raise ValueError('D7 requires the original ungraded catalog')
    cases = {c['case_id']: c for c in catalog['cases']}
    if set(cases) != set(RULES) | {'NET-01','MD-31'}:
        raise ValueError(set(cases) ^ (set(RULES) | {'NET-01','MD-31'}))
    rows = []
    for variant, key in catalog['instances'].items():
        status, evidence, note = classify(variant, key)
        c = cases[key]
        rows.append(dict(instance=variant, case_id=key, priority=c['priority'], scope=status,
                         title=c['title'], note=note, evidence=evidence,
                         specification=c['source']+'#L'+str(c['line']), formal_case_passed=False))
    return rows


def main(root):
    rows = inventory(json.loads((root/'catalog.json').read_text('utf8')))
    inputs = [root/'catalog.json']
    for d in (root, root/'retest'):
        report = d/'four/verified.json'
        r = json.loads(report.read_text('utf8'))
        if not (r['real'] and r['logical']==12 and r['verified']==36 and r['denied']==2
                and r['relay_text_hits']==0 and r['formal_case_passed'] is False):
            raise ValueError('missing four-device evidence')
        if d != root and (not all(v['safe_export'] for v in r['devices'].values()) or
                          any(r['devices'][k]['temporary_final'] for k in ('U-W','V-W'))):
            raise ValueError('missing repair evidence')
        for name, checksum in r['inputs'].items():
            if sha(report.parent/name) != checksum:
                raise ValueError('changed evidence '+name)
        inputs.extend([report,d/'freeze.json'])
    summary = {p:dict(Counter(r['scope'] for r in rows if r['priority']==p)) for p in ['P0','P1','P2']}
    totals = Counter(r['scope'] for r in rows)
    out = root/'ledger'
    out.mkdir(exist_ok=False)
    with (out/'instances.csv').open('x',encoding='utf-8-sig',newline='') as file:
        writer=csv.DictWriter(file,fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    failures=[
        dict(source='D4', item='MD-15', result='满载时出现 503，低负载通过，满载风险未消除'),
        dict(source='D5单', item='REC-01', result='备份夹带群消息事件，修复后分批验证'),
        dict(source='D6', item='MSG-03', result='长历史首测四源超时，D6 追加候选达标'),
        dict(source='D7', item='SEC-03', result='两端诊断标记初测失败，修复后核查新旧样本及四端导出'),
        dict(source='D7', item='NET-06', result='中断残留临时文件，新格式写后回收复测通过'),
    ]
    record=dict(failure_history=failures, parents=176, variants=len(rows), counts=dict(totals), priorities=summary,
                references=REF, inputs={str(p.relative_to(root)):sha(p) for p in inputs},
                common_candidate=None, first_stage_passed=False, formal_case_passed=False,
                instances=rows)
    (out/'index.json').write_text(json.dumps(record,ensure_ascii=False,indent=2)+'\n','utf8')
    lines=['# D7 第一阶段逐项核销','',
           '2026-12-29。第一阶段未通过。下表保留 176 个父项及 406 个初始实例。专项通过只表示对应版本和范围的实测结果。缺少统一候选，不能据此计算第一阶段通过率。','',
           '各行按原用例顺序排列。未测表示未找到该四端场景的充分记录。部分表示已有相关子步骤，仍须按原清单补齐。优先级沿用源清单。暂缓仅指明确列出的 N2 实例。','',
           '| 状态 | P0 | P1 | P2 | 合计 |','|---|---:|---:|---:|---:|']
    for status,count in totals.items():
        lines.append('| '+status+' | '+' | '.join(str(summary[p].get(status,0)) for p in summary)+f' | {count} |')
    lines += ['', '## 首败与复测', '']
    for failure in failures:
        ref=failure['source']
        lines.append(f"- [{ref}](../{REF[ref]}) {failure['item']} {failure['result']}")
    lines += ['', '失败历史、修复及同机满载风险见 [D7 结论](D7-20261229-FINAL.md)。中断、首败和修复批次不相加。第二阶段行仅表示后续正式门槛，相关核心子项仍按第一阶段要求核对。']
    last = ''
    for r in rows:
        group = r['case_id'].split('-')[0]
        if group!=last:
            lines += ['', '## '+group, '', '| 实例 | 级别 | 范围 | 证据 | 结论边界 |','|---|---|---|---|---|']
            last = group
        refs = ' '.join(f'[{i}](../{REF[i]})' for i in r['evidence'].split())
        lines.append(f"| [{r['instance']}](../{r['specification']}) | {r['priority']} | {r['scope']} | {refs} | {r['note']} |")
    (out/'D7-20261229-LEDGER.md').write_text('\n'.join(lines)+'\n','utf8')
    print(totals,summary)


if __name__=='__main__':
    main(Path(sys.argv[1]).resolve(strict=True))

