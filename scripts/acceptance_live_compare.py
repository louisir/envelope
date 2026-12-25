"""Compare offline diagnostic archives. Exit 0 means a new report was written."""
import argparse
import math
from pathlib import Path
import re
import sys

if __package__:
    from .acceptance_evidence import read
else:
    from acceptance_evidence import read


WINDOWS = ('U-W', 'V-W')
PHONES = ('U-A', 'V-A')
MISSING = '缺测'


def require(ok):
    if not ok:
        raise ValueError('inconsistent archive')


def value(x):
    """Only numeric data can flow from measurements into Markdown."""
    if x is None:
        return MISSING
    require(type(x) in (float, int) and math.isfinite(x))
    return str(x) if type(x) is int else f'{x:.3f}'.rstrip('0').rstrip('.')


def fields(data, *keys):
    if not data or all(data.get(k) is None for k in keys):
        return MISSING
    return '/'.join(value(data.get(k)) for k in keys)


def ratio(n, total):
    return value(n) + '/' + value(total) if n is not None and total is not None else MISSING


def distribution(data):
    if not data or not data.get('n'):
        return MISSING
    require(type(data['n']) is int and data['n'] > 0)
    p95 = data.get('p95_ms') if data.get('missing') == 0 and data['n'] >= 20 else None
    return '/'.join(value(v) for v in (data.get('median_ms'), p95, data.get('max_ms')))


def load_round(root, tag):
    require(re.fullmatch('[A-Z0-9]{2,16}', tag))

    def load(kind):
        path = root/f'{tag}-{kind}.json'
        require(not path.is_symlink())
        if kind != 'audit' and not path.exists():
            return {}
        require(path.is_file() and path.resolve(strict=True) == path)
        data = read(path)
        require(data['formal_case_passed'] is False)
        return data

    audit, cold, phases, stalls = (load(k) for k in ('audit', 'cold', 'phases', 'stalls'))
    require(audit['batch'] == tag and re.fullmatch(r'windows-live-v[0-9]+', audit['windows']))
    if audit.get('android') is not None:
        require(re.fullmatch('[0-9a-fA-F]{64}', audit['android']))
    require(type(audit['requested']) is int and audit['requested'] > 0
            and type(audit['expected']) is int and audit['expected'] == audit['requested'] * 3)
    hashes = audit.get('input_sha256', {})
    if cold:
        require(cold['auto_recovery'] == audit['backlog'] and cold['baseline'] == audit['pending-baseline'])
        if hashes:
            require(cold['source_sha256'] == hashes['recovery-events.json'])
    for name, digest in phases.get('sources_sha256', {}).items():
        if name+'.json' in hashes:
            require(hashes[name+'.json'] == digest)
    summary = stalls.get('summary', {})
    if stalls:
        # The stall archive has no batch hash. Compare only shared aggregates.
        require(stalls['limit_ms'] == 1000 and summary['samples'] == audit['requested'])
        visible = audit.get('all_visible', {})
        if visible:
            require(summary['incomplete'] == visible['missing']
                    and summary['within_limit']['samples'] == audit['all_visible_in_1s']
                    and all(summary[k] == visible[k] for k in ('median_ms', 'max_ms')))
    return audit, cold, phases, summary


def summary_rows(rounds):
    for audit, _, _, _ in rounds:
        apk = audit.get('android')
        yield [audit['batch'], audit['windows'], apk[:12] if apk else MISSING, value(audit['requested']),
               ratio(audit.get('all_visible_in_1s'), audit['requested']),
               distribution(audit.get('all_visible')), value(audit.get('all_visible', {}).get('missing'))]


def evidence_rows(rounds):
    for audit, _, _, _ in rounds:
        expected = audit['expected']
        observed = audit.get('observed', {})
        missing = {}
        for k in ('stored_ms', 'visible_ms', 'ack_ms'):
            if observed.get(k) is not None:
                require(type(observed[k]) is int and 0 <= observed[k] <= expected)
                missing[k] = expected - observed[k]
        duplicates = [fields(audit.get(d), 'duplicate_envelopes', 'duplicate_logical_messages') for d in WINDOWS]
        aligned = '一致' if audit.get('aligned') is True else '不一致' if audit.get('aligned') is False else MISSING
        flags = audit.get('diagnostic_flags')
        deficit = max(0, expected - audit['new']) if type(audit.get('new')) is int else None
        yield [audit['batch'], aligned, ratio(audit.get('verified'), expected),
               value(deficit), fields(audit, 'removed', 'regressions'),
               fields(missing, 'stored_ms', 'visible_ms', 'ack_ms'), *duplicates,
               value(len(flags)) if isinstance(flags, list) else MISSING]


def cold_rows(rounds):
    for audit, cold, _, _ in rounds:
        recovery = audit.get('backlog', {})
        automatic = recovery.get('automatic_only') is True and not recovery.get('interrupted')
        for phone in PHONES:
            obs = recovery.get('devices', {}).get(phone, {}) if automatic else {}
            stats = cold.get('stats', {}).get(phone, {}) if automatic else {}
            count = obs.get('pending')
            complete = (obs.get('complete') is True and type(count) is int and count > 0
                        and obs.get('stored') == obs.get('verified') == count and obs.get('duplicate_stores') == 0)
            if stats and complete:
                require(stats['count'] == count and stats['last_ms'] == obs['last_store_ms']
                        and 0 <= stats['within_10s'] <= count)
            yield [audit['batch'], phone, value(count), fields(obs, 'stored', 'verified', 'ack_events'),
                   value(obs.get('duplicate_stores')), ratio(stats.get('within_10s'), count) if complete else MISSING,
                   value(stats.get('first_ms')), value(obs.get('last_store_ms')) if complete else MISSING,
                   value(obs.get('last_ack_ms')) if complete and obs.get('ack_events') == count else MISSING]


def online_rows(rounds):
    for audit, _, _, _ in rounds:
        for device in WINDOWS + PHONES:
            data = [audit.get('metrics', {}).get(device+'/'+name, {})
                    for name in ('feedback_ms', 'queue_ms', 'all_visible_ms')]
            samples = {d['n']+d['missing'] for d in data if 'n' in d and 'missing' in d}
            require(len(samples) <= 1)
            yield [audit['batch'], device, value(next(iter(samples), None)), *(distribution(d) for d in data),
                   '/'.join(value(d.get('missing')) for d in data) if any(data) else MISSING]


def windows_rows(rounds):
    for audit, _, phases, _ in rounds:
        for device in WINDOWS:
            save = phases.get('windows', {}).get(device, {}).get('save_start', {})
            yield [audit['batch'], device, value(save.get('n')), value(save.get('missing')), distribution(save)]


def android_rows(rounds):
    for audit, _, phases, _ in rounds:
        for device in PHONES:
            data = phases.get('android', {}).get(device) or {}
            first = data.get('first_offsets_ms', {})
            stages = [data.get(k, {}) for k in ('directory', 'open', 'map_event', 'sql')]
            # A partial stage must not look like a full cold-start distribution.
            medians = [value(d.get('median_ms')) if d.get('n') and d['n'] == data.get('count')
                       and d.get('missing') == 0 else MISSING for d in stages]
            yield [audit['batch'], device, fields(first, 'sync_begin_ms', 'identity_ready_ms'),
                   fields(first, 'pull_begin_ms', 'pull_ready_ms'),
                   fields(data.get('pull_ms'), 'pull_request_ms', 'pull_verify_ms', 'pull_persist_ms'),
                   value(first.get('stored_ms')), '/'.join(medians) if any(v != MISSING for v in medians) else MISSING]


def stall_rows(rounds):
    for audit, _, _, stats in rounds:
        slow = stats.get('over_limit', {})
        yield [audit['batch'], value(stats.get('slow_rpc_count')), value(slow.get('samples')),
               value(slow.get('with_rpc')), value(slow.get('with_first_second_rpc')),
               fields(stats, 'incomplete', 'invalid_lines')]


def render(root, tags):
    require(tags and len(set(tags)) == len(tags))
    rounds = [load_round(root, tag) for tag in tags]
    lines = ['# 四端消息实验对比', '',
             '**仅供诊断，非正式验收。** 跨设备采用校时后的墙钟。耗时单位为毫秒，三项耗时按中位数 / P95 / 最大值排列。',
             '缺测不计成功。样本不足 20 条或有缺测时不列 P95。在线可见时间取发送后其余三端中最慢的一端。', '']

    apks = {(audit.get('android') or '').lower() for audit, *_ in rounds}
    if len(rounds) > 1 and (len(apks) > 1 or '' in apks):
        lines.extend(['**先核对 Android 可见判据。** APK 不同或缺少哈希。检查各轮是按屏幕矩形还是按聊天列表视口采集。'
                      '两种判据的耗时不能直接比较，列表数据源记录也不能代替可见事件。', ''])

    def table(title, headings, rows):
        cols = headings.split('|')
        lines.extend(['## '+title, '', '| '+' | '.join(cols)+' |', '|'+'---|'*len(cols)])
        for row in rows(rounds):
            require(len(row) == len(cols))
            lines.append('| '+' | '.join(row)+' |')
        lines.append('')

    table('版本与在线表现', '轮次|Windows|APK 哈希前缀|计划消息|1 秒内三端可见 / 计划|三端可见耗时|缺测', summary_rows)
    table('投递证据', '轮次|双副本|已验签 / 应投|新增缺口|移除/回退|缺测入库/可见/签收|U-W 重复|V-W 重复|诊断标记数',
          evidence_rows)
    lines.extend(['新增缺口为应投数超过副本新增数的部分。重复按信封 / 逻辑消息统计，范围为各 Windows 的完整存储。未验签或缺测不能据此认定丢失。', ''])
    table('Android 冷启动自动补收', '轮次|设备|待收|入库/验签/签收事件|重复入库|10 秒内入库 / 待收|首条入库|最后入库|最后签收',
          cold_rows)
    table('在线分发送端', '轮次|发送端|消息数|反馈耗时|入队耗时|三端可见耗时|缺测反馈/入队/可见', online_rows)
    table('Windows 保存', '轮次|设备|完整次数|缺测次数|每次耗时', windows_rows)
    table('Android 冷启动阶段', '轮次|设备|同步开始/身份就绪|拉取开始/完成|请求/验签/持久化耗时|首条入库|目录/开信/映射/SQL 中位数',
          android_rows)
    lines.extend(['启动节点从启动指令起算。请求、验签和持久化取首次拉取，每条消息的分段中位数仅列完整观测。', ''])
    table('etcd 慢 RPC 与在线消息的时间重叠', '轮次|慢 RPC 数|超 1 秒消息|期间有重叠|首秒有重叠|缺测消息/无效日志行', stall_rows)
    lines.append('重叠仅说明时间相交，不能据此归因。')
    return '\n'.join(lines)+'\n'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dir', type=Path, required=True)
    parser.add_argument('--tags', nargs='+', required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        require(not any(str(path).startswith(('//', '\\\\')) for path in (args.dir, args.out)))
        result = render(args.dir.resolve(strict=True), args.tags)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        with args.out.open('x', encoding='utf-8') as output:
            output.write(result)
        return 0
    except (ValueError, TypeError, OSError, KeyError, AttributeError, OverflowError, RecursionError) as exc:
        print('Offline comparison rejected: '+type(exc).__name__, file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
