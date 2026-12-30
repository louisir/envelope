"""Compare full D6 runs. Phase correlations are diagnostic only, never filters."""
from pathlib import Path
from collections import Counter
from bisect import bisect_left, bisect_right
import argparse

import load_stats
from acceptance_evidence import read, sha, write_new
from acceptance_live_phases import windows_timings


def analyze(path):
    report = read(path/'report.json')
    plan = read(path/'plan.json')['samples']
    events = read(path/'events.json')
    cpu = read(path/'host-cpu.json')['intervals']
    if (len(cpu) != len(plan) or len(plan) != 400 or report['verified'] != 1200 or
            report['pending'] or report['observed'] != dict(stored_ms=1200, visible_ms=1200, ack_ms=1200) or
            report['events_sha256'] != sha(path/'events.json') or not report['aligned']):
        raise ValueError('incomplete four-source run')
    offsets = report['offsets_ms']
    devices = {}
    for d in ('U-W','V-W'):
        file = path/(d+'-phases.json')
        phases = read(file)
        counts = Counter(row['stage'] for row in phases)
        retries = sorted(row['at_ms'] for row in phases if row['stage']=='discover_retry')
        saves = [sum(stage['stage']=='save' for stage in e['stages'])
                 for e in events[d] if e['type']=='send' and e['text'] in plan]
        if len(saves)!=100:
            raise ValueError('wrong number of Windows sends')
        timings = windows_timings(phases)
        slow = with_retry = 0
        for i,(marker,src) in enumerate(plan.items()):
            if d==src or cpu[i]['cpu_percent']>=55:
                continue
            sent, = [e for e in events[src] if e['type']=='send' and e.get('text')==marker]
            visible, = [e for e in events[d] if e['type']=='visible' and e.get('text')==marker]
            start = sent['click_ms']-offsets[src]+offsets[d]
            end = visible['visible_ms']
            if end-start>850:
                slow += 1
                with_retry += int(bisect_right(retries,end)>bisect_left(retries,start))
        devices[d] = dict(sha256=sha(file), lag_one=counts['discover_leader_gap_one'],
                          retries=len(retries), routed=counts['routed_store_dispatched'],
                          saves_per_send=Counter(saves), save_ms=timings['save_start'],
                          slow_low_load_wall=slow, overlapping_retry=with_retry)
    return dict(windows=devices, warnings=Counter(issue[2] for issue in report['issues']),
                report_sha256=sha(path/'report.json'), load=load_stats.analyze(path))


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('batch',type=Path)
    parser.add_argument('output',type=Path)
    args=parser.parse_args()
    write_new(args.output,analyze(args.batch))

