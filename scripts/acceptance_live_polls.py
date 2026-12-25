"""Offline Windows status poll and first store observations.

A save with the same byte count can contain different data. Never treat
length equality as proof of a redundant save or as an instruction to skip it.
"""
import argparse
from collections import Counter
from pathlib import Path

if __package__:
    from .acceptance_evidence import read, sha, write_new
    from .acceptance_live_stalls import local, source, require
    from .acceptance_live_storage import summarize
else:
    from acceptance_evidence import read, sha, write_new
    from acceptance_live_stalls import local, source, require
    from acceptance_live_storage import summarize


def summarize_polls(phases, saves):
    require(summarize(saves, phases, [], 0)['complete'])
    require(len({p['session_id'] for p in phases}) == 1)
    store_ids, responses, groups = [], {}, []
    group = None
    index = 0
    for p in phases:
        stage = p['stage']
        if stage == 'http_store':
            require(p['request'] not in store_ids)
            store_ids.append(p['request'])
        elif stage == 'http_headers' and p['request'] in store_ids:
            require(p['request'] not in responses and type(p['status']) is int and 100 <= p['status'] <= 599)
            responses[p['request']] = p['status']
        elif stage == 'sync_gate':
            require(group is None)
            group = dict(http=0, single=0, multi=0, cursor=0, unchanged=0, indices=[])
        elif stage == 'sync_released':
            require(group is not None)
            if sum(group[k] for k in ('http', 'single', 'multi')):
                groups.append(group)
            group = None
        elif stage == 'save_start':
            if group is not None and group['http']:
                group['indices'].append(index)
            index += 1
        elif stage == 'http_delivery' or stage.startswith('poll_'):
            require(group is not None)
            field = {'http_delivery': 'http', 'poll_single_page': 'single',
                     'poll_multi_page': 'multi', 'poll_cursor_saved': 'cursor',
                     'poll_single_unchanged': 'unchanged'}[stage]
            group[field] += 1
    require(group is None and index == len(saves))
    for g in groups:
        require(g['single'] + g['multi'] <= 1 and g['cursor'] <= g['multi']
                and g['unchanged'] <= g['single'])
        require(not g['unchanged'] or not g['indices'])
        require(not g['cursor'] or g['indices'])
    counts = Counter(len(g['indices']) for g in groups)
    subset = [i for g in groups for i in g['indices']]
    equal = [i for g in groups if len(g['indices']) == 1 for i in g['indices']
             if i and saves[i]['plaintext_bytes'] == saves[i-1]['plaintext_bytes']]
    return dict(sync_polls=len(groups), requests=sum(g['http'] for g in groups),
                page_markers_present=any(g['single'] or g['multi'] for g in groups),
                single=sum(g['single'] for g in groups), multi=sum(g['multi'] for g in groups),
                cursor_commits=sum(g['cursor'] for g in groups),
                single_unchanged=sum(g['unchanged'] for g in groups),
                saves_per_poll=dict(counts), saves_after_request=len(subset),
                file_bytes_after_request=sum(saves[i]['file_bytes'] for i in subset),
                single_save_same_length=len(equal), saves_total=len(saves),
                first_three_store_http=[responses.get(i) for i in store_ids[:3]],
                store_http=dict(Counter(responses.values())), store_missing=len(store_ids)-len(responses))


def analyze(batch):
    root = local(Path(batch))
    result = dict(formal_case_passed=False, equal_size_implies_equal_content=False, devices={})
    for role in ('U-W', 'V-W'):
        p = source(root, role+'-phases.json')
        s = source(root, role+'-vault.json')
        result['devices'][role] = dict(phases_sha256=sha(p), vault_sha256=sha(s),
                                       **summarize_polls(read(p), read(s)))
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--batch', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    try:
        require(not local(args.out).is_relative_to(local(args.batch)))
        write_new(args.out, analyze(args.batch))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise SystemExit('Invalid phase inputs or output path') from None
