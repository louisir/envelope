"""Derive the 21-row supplement only. Never update the historic ledger."""
from pathlib import Path
import csv,json,hashlib,sys
from review import need,review

ROOT=Path(__file__).resolve().parents[4]
base=ROOT/'artifacts/acceptance'
work=base/'Boundaries-20261230-2136'
prior=base/'Recovery-20261230-1657'
original=prior/'review/rechecked.csv'
read=lambda f:json.loads(f.read_text('utf8'))
def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def main():
    need(digest(original)=='87462b65644acbb2e75450cad01f7df9d8bdc7c2a4a9a27ab530dfcad36fcb8c','base mismatch')
    with original.open(encoding='utf-8-sig',newline='') as src:
        rows=[r for r in csv.DictReader(src) if r['处理方式']=='其他功能与边界']
    need(len(rows)==len(set(r['instance'] for r in rows))==21 and sum(r['priority']=='P0' for r in rows)==19,'scope')
    evidence=[original,base/'Trial-20261230-2135/candidate-summary.json']
    for loc,key,n in [(prior/'retry/groups_301719','negative',18),(prior/'retry/epochs_301712','denied',24),
                      (base/'P0-20261230-0403/v9/guarded_v9','requests',14)]:
        report=read(loc/'verified.json')
        need(report['real'] and report[key]==n and report['trace']==digest(loc/'trace.jsonl'),'old trace')
        evidence.append(loc/'verified.json')
    need(read(prior/'review/pairing.json')['count']==24,'pairing')
    evidence.append(prior/'review/pairing.json')
    for log,pattern in [('wgroups','Consensus independent group event scopes'),('android-final','+169: All tests passed!'),
                        ('roles-checked','4 passed; 0 failed'),('md-checked','[PASS] Multi-device account binding'),
                        ('wdelivery','[PASS] Windows P2P text'),('ha','1 passed; 0 failed'),('switch','pending and fresh deliveries completed after handover'),
                        ('header','+11: All tests passed!'),('portable-final-groups','[PASS] Group invitation'),
                        ('portable-final-delivery','[PASS] Durable delivery'),('portable-final-multidevice','[PASS] Multi-device account binding'),('device','signed_expiration_boundaries ... ok')]:
        path=work/(log+'.log')
        need(pattern in path.read_text('utf8'),log)
        evidence.append(path)
    run=None
    if len(sys.argv)==2:
        run=Path(sys.argv[1]).resolve(strict=True)
        result=review(run)
        need(result['real'] and result==read(run/'boundaries.json'),'review')
        evidence.append(run/'boundaries.json')
    notes={
        'GRP-07':('非群主管理拒绝，合法更新，跨群事件冲突回滚与后续计数','两平台真实群管理界面核对'),
        'MD-07':('独立待绑定申请、串包、重复完成、过期边界与正向绑定','用户比对指纹、取消、批准、坏快照提示与恢复'),
        'MD-09':('24 次关联角色检查、只读身份、禁止管理、服务端名单所有者校验','设备管理与系统下载目录核对，完整线上管理请求证据'),
        'MD-27':('四种最终权限检查，隔离双副本撤销后切主，旧端撤销保留，有效端签收积压与新消息','四端双平台轮换撤销，四种在途操作与切主同轮联验'),
        'MSG-08':('Windows 回环直接、邮箱与文件重放','系统选文件入口与未读显示'),
        'OFF-04':('历史错误收件人与损坏文件拒绝','系统文件入口与发送者身份不符组合'),
        'SEC-03':('历史中继已知标记检查、双端脱敏回归','系统导出路径、系统临时目录和异常栈'),
        'SEC-04':('历史测试中继存储标记检查','完整传输与服务端异常路径同轮复核'),
        'SEC-05':('三种群跨群编号冲突拒绝、计数复用与合法恢复，历史身份验证回归','同轮认证与上下文组合实测'),
        'SEC-09':('输入边界检查','系统入口错误可读性及持续资源趋势'),
    }
    actual={'MSG-08':'直连丢回执后邮箱签收并两次冷启动离线导入',
            'OFF-04':'四端错误收件人、流头、截断、内容损坏与正常恢复',
            'SEC-03':'四端应用诊断导出和服务文件已知样本无命中',
            'SEC-04':'同一密文摘要、标记与双副本存储核对',
            'SEC-09':'每端五类样本三轮，耗时、RSS、目录增量与重启检查'}
    if run and result.get('application'):
        actual['SEC-04']='直连、应用发出缓冲区与双副本存储无已知标记，损坏密封文件被拒'
        actual['SEC-03']='四端应用诊断导出、发送内容检查和服务端留存文件无已知标记'
    out=work/('ledger-'+(run.name if run else 'local'))
    out.mkdir()
    with (out/'21.csv').open('x',encoding='utf-8-sig',newline='') as f:
        writer=csv.writer(f)
        writer.writerow(['实例','等级','原条款','通过的检查','本轮四端增量','未覆盖','正式包验收'])
        for r in rows:
            code=r['instance'].split('_')[0]
            done,todo=notes[code]
            writer.writerow([r['instance'],r['priority'],r['specification'],done,actual[code] if run and code in actual else '见已有批次与本地回归',todo,'待正式包复核'])
    (out/'inputs.json').write_text(json.dumps({str(p.relative_to(ROOT)):digest(p) for p in evidence},indent=2),'utf8')
    print(out, len(rows))
if __name__=='__main__':main()

