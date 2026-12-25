"""Offline analysis of v28 Windows N3 stores and receipt work in a single session.

Run with python -B -m scripts.stage1.windows_save_phases --batch ... --out ...
The inputs are a completed, audited, all-foreground four-device N3 batch.
No deployment, timing verdict, file-content equality or avoidable I/O is inferred.
"""
import argparse
from collections import Counter, defaultdict
import hashlib
from pathlib import Path

from .. import acceptance_live_result_writes as writes
from ..acceptance_evidence import loads, write_new
from ..acceptance_live_report import distribution
from ..acceptance_live_stalls import local, require, source


def summarize(rows):
    return dict(count=len(rows), file_bytes=sum(r['file_bytes'] for r in rows),
                **{k: sum(r[k] for r in rows) for k in (*writes.storage.VAULT_STEPS, 'total_us')},
                duration=distribution([r['total_us']/1000 for r in rows]))


def _match_post(post, start, requests):
    """v28 records the HTTP lifecycle immediately before each successful result save."""
    require([p['stage'] for p in post] == ['http_results', 'http_headers', 'http_body', 'http_end'])
    request = post[0]['request']
    require(request > 0 and request not in requests and all(p['request'] == request for p in post))
    require(post[1]['status'] == 200)
    times = [p['elapsed_us'] for p in post] + [start['elapsed_us']]
    require(times == sorted(times))
    requests.add(request)
    return times[3]-times[0]


def _cycle(phases, start, stop, following, slots, requests):
    """Match the serial result loop. Roster requests outside this loop can overlap."""
    posts = [i for i in range(start, stop) if phases[i]['stage'] == 'http_results']
    require(len(posts) == 20 and len(slots) >= 21)
    pulls = [i for i in range(start, stop) if phases[i]['stage'] == 'http_pull']
    require(pulls and pulls[-1] < posts[0])
    sig, receipts = slots[-21], slots[-20:]
    require(sig[1] == 'signatures' and all(kind == 'receipt' for _, kind, _ in receipts))
    require(all(kind in ('text', 'unmarked') for _, kind, _ in slots[:-21]))
    times = [phases[start]['elapsed_us'], phases[pulls[0]]['elapsed_us'], phases[sig[0]+1]['elapsed_us']]
    http = 0
    for j, (i, _, _) in zip(posts, receipts):
        http += _match_post(phases[j:i], phases[i], requests)
        times.extend((phases[j]['elapsed_us'], phases[i+1]['elapsed_us']))
    release = phases[stop]['elapsed_us']
    times.append(release)
    require(times == sorted(times))
    first = phases[posts[0]]['elapsed_us']
    next_pull = following
    require(next_pull is None or next_pull >= release)
    disk = sum(r['total_us'] for _, _, r in receipts)
    require(http+disk <= release-first+len(posts))
    return dict(saves=len(slots), posts=len(posts), result_http_us=http,
                signature_save_us=sig[2]['total_us'], receipt_save_us=disk,
                first_post_to_release_us=release-first,
                release_to_next_pull_us=None if next_pull is None else next_pull-release,
                first_post_to_next_pull_us=None if next_pull is None else next_pull-first)


def _next_pull(phases, stop):
    """Only an immediately adjacent, complete sync may supply the next pull."""
    gate, pull = None, None
    for i in range(stop+1, len(phases)):
        p = phases[i]
        if p['stage'] == 'sync_gate':
            require(gate is None and phases[stop]['elapsed_us'] <= p['elapsed_us'])
            gate = p['elapsed_us']
        elif p['stage'] == 'http_pull' and pull is None:
            require(gate is not None and gate <= p['elapsed_us'])
            pull = p['elapsed_us']
        elif p['stage'] == 'sync_released':
            require(gate is not None and (pull is None or pull <= p['elapsed_us']))
            return pull
    return None


def trace(phases, pairs, events):
    """Bind every store/receipt timestamp to a commit. Never guess from file sizes."""
    require(len(events) == len({e['envelope_id'] for e in events}) == len({e['text'] for e in events}) == 100)
    expected = {k: Counter(e[k] for e in events) for k in ('stored_ms', 'ack_ms')}
    observed = {k: Counter() for k in expected}
    stages = [p['stage'] for p in phases]
    starts = [i for i, name in enumerate(stages) if name == 'save_start']
    require(len(starts) == len(pairs) > 0)
    slots = []
    for i, (a, b, row) in zip(starts, pairs):
        require(stages[i+1] == 'save_done' and phases[i] == a and phases[i+1] == b)
        after = stages[i+2]
        if after == 'pull_batch_committed':
            require(stages[i+3:i+8] == ['pull_imported']*5)
            kind = 'text'
            observed['stored_ms'][b['at_ms']] += 5
        elif after == 'result_signatures_saved':
            kind = 'signatures'
        elif i >= 4 and stages[i-4] == 'http_results':
            kind = 'receipt'
            observed['ack_ms'][b['at_ms']] += 1
        else:
            kind = 'unmarked'
        slots.append((i, kind, row))
    # This diagnostic intentionally declines even a 1 ms mismatch. The standard
    # outage report still works if SampleTime and save_done straddle a tick.
    require(expected == observed)
    require(stages.count('pull_imported') == stages.count('http_results') == 100
            and stages.count('pull_batch_committed') == 20 and stages.count('result_signatures_saved') == 5
            and 'pull_duplicate' not in stages)
    left = max(i for i in range(starts[0]) if stages[i] == 'sync_gate')
    right = stages.index('sync_released', starts[-1])
    bounds = [i for i in range(left, right+1) if stages[i] in ('sync_gate', 'sync_released')]
    require([stages[i] for i in bounds] == ['sync_gate', 'sync_released']*5)
    requests, cycles = set(), []
    for start, stop in zip(bounds[::2], bounds[1::2]):
        following = _next_pull(phases, stop)
        require(stop == right or following is not None)
        group = [s for s in slots if start < s[0] < stop]
        cycles.append(_cycle(phases, start, stop, following, group, requests))
    require(sum(c['saves'] for c in cycles) == len(slots))
    kinds = defaultdict(list)
    for _, kind, row in slots:
        kinds[kind].append(row)
    first = min(i for i, (_, k, _) in enumerate(slots) if k == 'text')
    last = max(i for i, (_, k, _) in enumerate(slots) if k == 'text')
    require(all(k not in ('receipt', 'signatures') for _, k, _ in slots[:last+1]))
    return dict(by_marker={k: summarize(rows) for k, rows in kinds.items()},
                before_first_text=first, through_last_text=last+1,
                unmarked_ordinals=[j for j, (_, k, _) in enumerate(slots, 1) if k == 'unmarked'],
                through_last_text_cost=summarize([s[2] for s in slots[:last+1]]),
                after_last_text_cost=summarize([s[2] for s in slots[last+1:]]),
                cycles=cycles, total=summarize([s[2] for s in slots]))


def _match_snapshot(info, samples, receives, origin):
    require(len(samples) == len(receives) == 100 and set(samples) == {r['text'] for r in receives}
            and info['ok'] is True and len(info['messages']) == info['message_count'] == info['preexisting_count']+100
            and info['duplicate_envelopes'] == info['duplicate_logical_messages'] == 0
            and all(e['session_id'] == e['mono_session'] == info['session_id']
                    and origin <= e['stored_ms'] <= e['ack_ms'] for e in receives))
    new = [r for r in info['messages'] if r['preexisting'] is False]
    require(len(new) == 100 and sum(r['preexisting'] is True for r in info['messages']) == info['preexisting_count'])
    require(all(r['ack_replicated'] is True and r['direction'] == 'incoming' for r in new))

    def key(r):
        return r['text'], r['envelope_id'], r['logical_message_id'], r['direction']

    require({key(r) for r in new} == {key(r) for r in receives})
    require(len({r['logical_message_id'] for r in new}) == 100)


def analyze(batch):
    batch = local(Path(batch))
    report = writes.analyze(batch)
    require(report['profile']['complete'] and report['windows_build'] == 'windows-live-v28'
            and report['samples'] == report['verified'] == 100)
    device = report['device']

    def pinned(name):
        path = source(batch, name)
        require(path == batch/name)
        data = path.read_bytes()
        require(hashlib.sha256(data).hexdigest() == report['input_sha256'][name])
        return loads(data)

    info = pinned(device+'-inspect.json')
    samples = pinned('plan.json')['samples']
    receives = [r for r in pinned('events.json')[device] if r['type'] == 'receive' and r.get('text') in samples]
    origin = pinned('outage.json')['online_ms'] + report['clock_offset_ms']
    _match_snapshot(info, samples, receives, origin)
    phases = pinned(device+'-phases.json')
    profile, rows = writes._ledger(phases, pinned(device+'-vault.json'), info['session_id'],
                                   report['clock_offset_ms'])
    require(profile['complete'])
    return dict(formal_case_passed=False, temporal_association_only=True,
                windows=report['windows_build'], device=device, history=info['preexisting_count'],
                messages=len(receives), stored_wall_ms=report['stored_ms'], ack_wall_ms=report['ack_ms'],
                input_sha256=report['input_sha256'], **trace(phases, rows, receives))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--batch', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        require(not local(args.out).is_relative_to(local(args.batch)))
        write_new(args.out, analyze(args.batch))
    except writes.ERRORS:
        return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
