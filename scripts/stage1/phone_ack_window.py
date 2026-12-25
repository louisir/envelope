"""Timing between stores 100 and 101 in an already verified, pre-chat capture.

Use only after mixed_delivery.automatic_rows has checked receiver, envelope,
direction, sender, command and session bindings. Old clients lack signed-result
timings. Never derive those timings from the gaps between receipts.
"""
from collections import defaultdict

from ..acceptance_live_stalls import require


_PARTS = ('ack_prepare_us', 'ack_request_us', 'ack_mark_us')
_FIELDS = set(_PARTS) | {'ack_total_us', 'ack_signature_reused', 'ack_batch_seq',
                         'ack_batch_size', 'ack_batch_index'}


def _timings(rows):
    totals = dict.fromkeys(_PARTS, 0)
    batches = defaultdict(set)
    sizes = {}
    reused = measured = 0
    for r in rows:
        if not _FIELDS.intersection(r):
            continue
        require(_FIELDS <= r.keys())
        require(type(r['ack_signature_reused']) is bool)
        require(all(type(r[k]) is int and r[k] >= 0 for k in _FIELDS - {'ack_signature_reused'}))
        seq, size, index = (r[k] for k in ('ack_batch_seq', 'ack_batch_size', 'ack_batch_index'))
        require(seq > 0 and 1 <= index <= size <= 50)
        require(sizes.setdefault(seq, size) == size and index not in batches[seq])
        batches[seq].add(index)
        require(sum(r[k] for k in _PARTS) == r['ack_total_us'])
        measured += 1
        reused += int(r['ack_signature_reused'])
        for k in _PARTS:
            totals[k] += r[k]
    return dict(measured=measured, missing=len(rows)-measured,
                observed_parts_us=totals if measured else None,
                reused_signatures=reused if measured else None,
                observed_batches=[dict(seq=seq, expected=size, measured=len(batches[seq]),
                                       missing_positions=sorted(set(range(1,size+1))-batches[seq]))
                                  for seq, size in sorted(sizes.items())])


def analyze(rows, samples):
    """Use the original append order to break equal monotonic timestamps."""
    require(len(samples) > 100)
    selected = [r for r in rows if r['text'] in samples and r['type'] in ('stored','ack')]
    require(len({r['mono_session'] for r in selected}) == 1)
    stored, acks = {}, {}
    last = {'stored': -1, 'ack': -1}
    for r in selected:
        kind, eid = r['type'], r['envelope_id']
        tick = r[kind+'_mono_ms']
        require(type(tick) is int and tick >= 0 and tick >= last[kind])
        last[kind] = tick
        if kind == 'stored':
            require(eid not in stored)
            stored[eid] = r
        else:
            require(eid in stored and eid not in acks and r['text'] == stored[eid]['text'])
            require(r['stored_mono_ms'] == stored[eid]['stored_mono_ms'] <= tick)
            acks[eid] = r
    require(stored.keys() == acks.keys() and len(stored) == len(samples))
    require({r['text'] for r in stored.values()} == set(samples))
    first = set(list(stored)[:100])
    begin = list(stored.values())[99]['stored_mono_ms']
    end = list(stored.values())[100]['stored_mono_ms']
    group = [r for eid,r in acks.items() if eid in first]
    require(len(group) == 100)
    return dict(formal_case_passed=False, samples=len(samples), gap_ms=end-begin,
                first_100_acks_strictly_before_store_101=sum(r['ack_mono_ms'] < end for r in group),
                relative_to_store_100_ms={str(n):group[n-1]['ack_mono_ms']-begin for n in (1,50,100)},
                first_100_observed=_timings(group), all_observed=_timings(list(acks.values())))
