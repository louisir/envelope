"""Offline Windows breakdown of the two durable saves before first upload.

Use the same process's ordered phase and vault observations. Do not join by
wall time, subtract unrelated percentiles or estimate a new format's speed.
"""
import argparse
import hashlib
from pathlib import Path

if __package__:
    from .acceptance_evidence import loads, write_new
    from .acceptance_live_write_overlap import (WINDOWS, VAULT_STEPS, distribution, local,
                                                require, source, timeline)
else:
    from acceptance_evidence import loads, write_new
    from acceptance_live_write_overlap import (WINDOWS, VAULT_STEPS, distribution, local,
                                               require, source, timeline)


def paired_costs(vault, phases, count):
    # timeline validates one process session, expected send count, phase
    # boundaries, equal ledger lengths, timestamps and exact component totals.
    writes, _, _ = timeline(vault, phases, 0, count)
    pairs, first = [], None
    for record, (_, _, position, _) in zip(vault, writes, strict=True):
        if position is None:
            require(first is None)
        elif position == 1:
            require(first is None)
            first = record
        else:
            require(position == 2 and first is not None)
            fields = {key: first[key] + record[key] for key in (*VAULT_STEPS, 'total_us')}
            fields['files_bytes'] = first['file_bytes'] + record['file_bytes']
            fields['file_write_path_us'] = sum(fields[k] for k in
                                  ('open_us', 'write_us', 'drain_us', 'flush_us', 'close_us', 'replace_us'))
            fields['other_steps_us'] = fields['total_us'] - fields['file_write_path_us']
            pairs.append(fields)
            first = None
    require(first is None and len(pairs) == count)

    def summary(group):
        return dict(samples=len(group), cumulative_file_bytes=sum(x['files_bytes'] for x in group),
                    **{k[:-3]+'_ms': distribution([x[k]/1000 for x in group])
                       for k in (*VAULT_STEPS, 'total_us', 'file_write_path_us', 'other_steps_us')})

    # Choose complete sends, not the individually slowest phase of each step.
    slowest = sorted(pairs, key=lambda x: x['total_us'], reverse=True)[:(count+9)//10]
    return dict(all_sends=summary(pairs), first_send=summary(pairs[:1]),
                slowest_tenth=summary(slowest))


def analyze(batch):
    batch = local(Path(batch))
    hashes = {}

    def read_file(name):
        path = source(batch, name)
        require(path == batch/name)
        data = path.read_bytes()
        hashes[name] = hashlib.sha256(data).hexdigest()
        return loads(data)

    samples = read_file('plan.json')['samples']
    report = read_file('report.json')
    rows = report['rows']
    require(isinstance(samples, dict) and samples and isinstance(rows, list)
            and len(rows) == report['samples'] == len(samples)
            and all(type(row.get('send_count')) is int and row['send_count'] == 1 for row in rows)
            and {row['sample']: row['source'] for row in rows} == samples)
    devices = {}
    for device in WINDOWS:
        count = sum(sender == device for sender in samples.values())
        if count:
            devices[device] = paired_costs(read_file(device+'-vault.json'),
                                            read_file(device+'-phases.json'), count)
    require(devices)
    return dict(formal_case_passed=False, timing='local_vault_duration_ms',
                devices=devices, input_sha256=hashes)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--batch', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    try:
        require(not local(args.out).is_relative_to(local(args.batch)))
        write_new(local(args.out), analyze(args.batch))
    except (OSError, ValueError, TypeError, AttributeError, KeyError, IndexError, OverflowError):
        raise SystemExit(2) from None
