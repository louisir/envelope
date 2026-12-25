"""Build a traceable product/MD/HA catalog and check candidate-bound evidence."""
import argparse
from collections import Counter, defaultdict
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import sys

if __package__:
    from .acceptance_evidence import loads, read, sha, write_new
else:
    from acceptance_evidence import loads, read, sha, write_new


DOCS = Path(__file__).resolve().parents[1] / 'docs'
SOURCES = {'product': 'acceptance-checklist.md', 'md': 'multi-device-acceptance-plan.md',
           'ha': 'relay-ha-acceptance.md'}
COUNTS = {'product': 112, 'md': 40, 'ha': 24}
TOKEN = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}')
HASH = re.compile(r'[0-9a-f]{64}')
GROUP_TYPES = ('ordinary', 'verified', 'consensus')
MD_FEATURES = (*GROUP_TYPES, 'file', 'offline', 'read', 'archive', 'restore', 'p2p', 'legacy')
ROUTES = ('direct', 'route', 'mailbox', 'recovery', 'ackloss')


def require(condition, message):
    if not condition:
        raise ValueError(message)


def text(value):
    return isinstance(value, str) and value.strip()


def token(value):
    return isinstance(value, str) and TOKEN.fullmatch(value)


def is_hash(value):
    return isinstance(value, str) and HASH.fullmatch(value) and value != '0' * 64


def digest(data):
    return hashlib.sha256(data).hexdigest()


def cases_from(group, lines):
    for number, line in enumerate(lines, 1):
        related = []
        if group == 'md':
            header = re.fullmatch(r'### (MD-\d{2}) (.+)', line)
            if not header:
                continue
            case, title = header.groups()
            description = next((s for s in lines[number:] if s.strip()), '')
            priority = re.match(r'\*\*优先级与方案：(P[01])，(.+?)\*\*', description)
            require(priority, f'missing priority for {case}')
            level, scope = priority.groups()
        else:
            if not re.match(r'^\|\s*[A-Z]+-\d+', line):
                continue
            fields = [s.strip() for s in line.strip('|').split('|')]
            require(len(fields) == 6, f'unexpected table layout at {group}:{number}')
            case, rating, title, _, references, _ = fields
            level, _, scope = rating.partition(' / ')
            if group == 'ha':
                related = references.split('、')
                scope = 'HA'
        require(re.fullmatch(r'[A-Z]+-\d{2}', case) and level in ('P0', 'P1', 'P2')
                and title.strip() and scope.strip(), f'invalid case at {group}:{number}')
        yield dict(case_id=case, group=group, priority=level, title=title, scope=scope, related=related,
                   source=SOURCES[group], line=number)


def minimum_axes(case):
    """Only directions stated explicitly. Environments and variants need review."""
    scope, key = case['scope'], case['case_id']
    if key == 'NET-01':
        return [f'{direction}_{mode}_{path}' for direction in ('A-W', 'W-A', 'A-A', 'W-W')
                for mode in ('single', 'multi') for path in ROUTES]
    if key == 'MD-31':
        return [f'{source}_{feature}' for source in ('A', 'W') for feature in MD_FEATURES]
    if key.startswith('GRP-'):
        kinds = {'GRP-02': ('ordinary',), 'GRP-03': ('verified',), 'GRP-04': ('verified',),
                 'GRP-05': ('consensus',), 'GRP-06': ('consensus',)}.get(key, GROUP_TYPES)
        return [f'owner-{owner}_{kind}' for owner in ('A', 'W') for kind in kinds]
    if key in ('MD-14', 'MD-36'):
        return [f'{d}_{n}' for n in ('N1', 'N2') for d in ('U-A', 'U-W', 'V-A', 'V-W')]
    if key in ('MD-23', 'MD-24'):
        return ['U-A', 'V-A'] if key == 'MD-23' else ['U-W', 'V-W']
    if case['group'] != 'product':
        return ['base']
    if '混群' in scope:
        return ['owner-A', 'owner-W']
    if scope.startswith('双端'):
        return ['A', 'W']
    if scope.startswith('A↔W'):
        return ['A-W', 'W-A']
    if scope == '全向':
        directions = ['A-W', 'W-A', 'A-A', 'W-W']
        if key == 'MSG-03':
            return [f'{d}_{n}' for d in directions for n in ('N1', 'N2', 'N3')]
        return directions
    return [scope] if scope in ('A', 'W') else ['base']


def catalog(docs):
    hashes, rows = {}, []
    for group, filename in SOURCES.items():
        raw = (docs / filename).read_bytes()
        hashes[filename] = digest(raw)
        batch = list(cases_from(group, raw.decode('utf-8-sig').splitlines()))
        require(len(batch) == COUNTS[group], f'unexpected {group} count, review scope')
        rows.extend(batch)
    hashes['acceptance-plan.md'] = sha(docs / 'acceptance-plan.md')
    index = {r['case_id']: r for r in rows}
    require(len(index) == len(rows), 'duplicate case id')
    for prefix, count in Counter(k.split('-')[0] for k in index).items():
        require(all(f'{prefix}-{n:02d}' in index for n in range(1, count + 1)),
                f'noncontiguous case ids in {prefix}')
    for row in rows:
        if row['group'] == 'ha':
            require(row['case_id'].startswith('HA-'), 'unexpected HA id')
            for other in row['related']:
                require(other in index and index[other]['group'] == 'product', 'bad HA reference')
                index[other]['related'].append(row['case_id'])
        row['minimum_axes'] = minimum_axes(row)
        if row['case_id'] in ('REC-05', 'REC-06', 'ID-02', 'SEC-10', 'UX-08'):
            row['review_hint'] = 'legacy_identity_rules'
        elif row['case_id'].startswith(('FILE-', 'GRP-', 'REC-', 'OFF-')):
            row['review_hint'] = 'product_and_multi_device'
        else:
            row['review_hint'] = 'scope_and_variants'
    return rows, hashes


def make_plan(candidate=None, matrix=None, docs=DOCS):
    require(candidate is None or is_hash(candidate), 'invalid candidate SHA-256')
    rows, hashes = catalog(docs)
    if matrix is None:
        matrix = {r['case_id']: dict(variants=r['minimum_axes'][:], basis='', reviewer='') for r in rows}
    require(isinstance(matrix, dict) and set(matrix) == {r['case_id'] for r in rows},
            'matrix must retain every parent')
    pending, instances = [], {}
    for row in rows:
        key = row['case_id']
        decision = matrix[key]
        require(isinstance(decision, dict) and set(decision) == {'reviewer', 'basis', 'variants'}
                and isinstance(decision['reviewer'], str) and isinstance(decision['basis'], str),
                f'invalid review for {key}')
        variants = decision['variants']
        require(isinstance(variants, list) and all(token(v) and len(v) <= 96 for v in variants)
                and len({v.casefold() for v in variants}) == len(variants), f'invalid variants for {key}')
        for axis in row['minimum_axes']:
            require(any(v == axis or v.startswith(axis + '_') for v in variants),
                    f'missing {key} / {axis}')
        if not text(decision['basis']) or not text(decision['reviewer']):
            pending.append(key)
        for variant in variants:
            instances[f'{key}_{variant}'] = key
    return dict(schema_version=1, candidate_sha256=candidate, sources_sha256=hashes, cases=rows,
                counts=dict(COUNTS), matrix=matrix, pending_review=pending, instances=instances)


def checked_file(root, reference):
    require(isinstance(reference, dict) and set(reference) == {'path', 'sha256'}
            and is_hash(reference['sha256']) and text(reference['path']), 'bad_evidence_reference')
    parts = reference['path'].split('/')
    require(all(x and x not in ('.', '..') and ':' not in x and '\\' not in x for x in parts),
            'bad_evidence_path')
    path = root.joinpath(*parts).resolve(strict=True)
    require(path.is_relative_to(root) and path.is_file() and path.stat().st_size > 0,
            'missing_or_empty_evidence')
    return path


def timestamp(value):
    require(text(value), 'missing_timestamp')
    instant = datetime.fromisoformat(value.replace('Z', '+00:00'))
    require(instant.tzinfo, 'missing_timezone')
    return instant


def check_delivery(instance, proof):
    """Compare pre-send intent to receiver observations, including unexpected rows."""
    _, direction, mode, path, *_ = instance.split('_')
    sent, received = proof.get('sent'), proof.get('received')
    require(isinstance(sent, list) and sent and isinstance(received, list), 'missing_delivery_trace')
    expected, envelopes, logical, sources = {}, set(), set(), set()
    for item in sent:
        require(isinstance(item, dict) and token(item.get('logical_id'))
                and item['logical_id'] not in logical and is_hash(item.get('body_sha256'))
                and token(item.get('source')) and item.get('platform') == direction[0],
                'invalid_send_manifest')
        logical.add(item['logical_id'])
        sources.add(item['source'])
        require(len(sources) == 1, 'mixed_sources')
        targets = item.get('targets')
        require(isinstance(targets, list) and len(targets) == (3 if mode == 'multi' else 1),
                'wrong_target_count')
        peers = []
        for target in targets:
            require(isinstance(target, dict) and token(target.get('device'))
                    and target['device'] != item['source'] and token(target.get('envelope_id'))
                    and target['envelope_id'] not in envelopes and target.get('platform') in ('A', 'W')
                    and target.get('role') in ('peer', 'mirror'), 'invalid_target')
            key = item['logical_id'], target['device']
            require(key not in expected, 'duplicate_target')
            expected[key] = item['body_sha256'], target
            envelopes.add(target['envelope_id'])
            if target['role'] == 'peer':
                peers.append(target['platform'])
            else:
                require(target['platform'] != direction[0], 'wrong_mirror')
        require(sorted(peers) == (['A', 'W'] if mode == 'multi' else [direction[-1]]),
                'wrong_peer_set')
    for row in received:
        require(isinstance(row, dict) and token(row.get('logical_id')) and token(row.get('device')),
                'invalid_receipt')
        key = row['logical_id'], row['device']
        require(key in expected, 'duplicate_or_unexpected_receipt')
        body, target = expected.pop(key)
        require(row.get('body_sha256') == body and row.get('envelope_id') == target['envelope_id']
                and all(row.get(k) is True for k in ('verified', 'reopened', 'ack_verified'))
                and all(type(row.get(k)) is int and row[k] == 1 for k in ('stored', 'displayed'))
                and row.get('false_success') is False, 'delivery_mismatch')
        trace = row.get('attempts')
        require(isinstance(trace, list) and trace and all(
            isinstance(t, dict) and t.get('envelope_id') == target['envelope_id']
            and t.get('via') in ROUTES[:3] and t.get('result') in ('failed', 'ack_lost', 'confirmed')
            for t in trace) and trace[-1]['result'] == 'confirmed'
            and all(t['result'] != 'confirmed' for t in trace[:-1]), 'invalid_attempt_trace')
        if target['role'] == 'peer' and target['platform'] == direction[-1]:
            if path in ROUTES[:3]:
                require([t['via'] for t in trace] == list(ROUTES[:ROUTES.index(path) + 1])
                        and all(t['result'] == 'failed' for t in trace[:-1]), 'wrong_route')
            elif path == 'recovery':
                require(row.get('pending_after_restart') is True and len(trace) >= 4
                        and [t['via'] for t in trace[:3]] == list(ROUTES[:3])
                        and all(t['result'] == 'failed' for t in trace[:3]), 'missing_recovery')
            else:
                require(any(t['result'] == 'ack_lost' for t in trace[:-1]), 'missing_ack_loss')
    require(not expected, 'missing_receipt')


def check_evidence(root, context, record, previous):
    ref = record.get('evidence')
    path = checked_file(root, ref)
    data = path.read_bytes()
    require(digest(data) == ref['sha256'], 'evidence_hash_mismatch')
    proof = loads(data.decode('utf-8-sig'))
    binding = {**context, **{k: v for k, v in record.items() if k != 'evidence'}}
    require(isinstance(proof, dict) and type(proof.get('attempt')) is int
            and all(proof.get(k) == v for k, v in binding.items()), 'foreign_evidence')
    require(all(text(proof.get(k)) for k in ('executor', 'expected', 'actual')),
            'empty_observation')
    start, finish = timestamp(proof.get('started_at')), timestamp(proof.get('finished_at'))
    require(start <= finish and (not previous or start >= previous), 'attempt_clock_order')
    files = proof.get('files')
    require(isinstance(files, list) and files, 'no_evidence_files')
    for item in files:
        raw = checked_file(root, item)
        require(raw != path and sha(raw) == item['sha256'], 'artifact_hash_mismatch')
    instance = record['instance_id']
    if record['status'] == 'passed':
        if instance.startswith('NET-01_'):
            check_delivery(instance, proof)
        elif instance.startswith(('MD-31_', 'GRP-')):
            require(text(proof.get('positive_observation')) and text(proof.get('negative_observation'))
                    and proof.get('feature_operational') is True, 'missing_functional_evidence')
    return finish


def evaluate(plan_path, results_path):
    raw_plan = plan_path.read_bytes()
    plan = loads(raw_plan.decode('utf-8-sig'))
    require(isinstance(plan, dict), 'expected plan object')
    baseline = make_plan(plan.get('candidate_sha256'), plan.get('matrix'))
    require(json.dumps(baseline, sort_keys=True) == json.dumps(plan, sort_keys=True),
            'plan or documentation changed, regenerate the plan')
    raw_results = results_path.read_bytes()
    results = loads(raw_results.decode('utf-8-sig'))
    require(isinstance(results, dict) and token(results.get('run_id'))
            and isinstance(results.get('attempts'), list), 'invalid results')
    context = dict(run_id=results['run_id'], plan_sha256=digest(raw_plan),
                   candidate_sha256=plan['candidate_sha256'])
    require(all(k in results and results[k] == v for k, v in context.items()),
            'candidate or plan mismatch')
    attempts = defaultdict(list)
    for record in results['attempts']:
        require(isinstance(record, dict) and token(record.get('instance_id'))
                and record['instance_id'] in plan['instances'], 'unknown instance')
        require(set(record) <= {'instance_id', 'attempt', 'status', 'retest_of', 'reason',
                                'issue_id', 'resolved_issue', 'evidence'}, 'unknown attempt field')
        require(type(record.get('attempt')) is int and record.get('status') in
                ('passed', 'failed', 'blocked', 'not_run'), 'invalid attempt')
        attempts[record['instance_id']].append(record)

    root = results_path.resolve().parent
    states, by_parent, errors = {}, defaultdict(Counter), []
    for instance, parent in plan['instances'].items():
        history = attempts[instance]
        state = 'not_run'
        previous = None
        for n, record in enumerate(history, 1):
            state = record['status']
            try:
                require(record['attempt'] == n, 'out_of_order_or_duplicate_attempt')
                if n > 1:
                    require(type(record.get('retest_of')) is int and record['retest_of'] == n - 1
                            and text(record.get('reason')) and state != 'not_run', 'unlinked_retest')
                    prior = history[n - 2]
                    if prior['status'] in ('failed', 'blocked'):
                        require(record.get('resolved_issue') == prior['issue_id'], 'wrong_retest_issue')
                else:
                    require('retest_of' not in record and 'resolved_issue' not in record,
                            'unlinked_retest')
                if state in ('failed', 'blocked'):
                    require(token(record.get('issue_id')), 'missing_issue')
                else:
                    require('issue_id' not in record, 'unexpected_issue')
                if state in ('passed', 'failed'):
                    require(context['candidate_sha256'], 'missing_candidate')
                    previous = check_evidence(root, context, record, previous)
            except (ValueError, OSError) as exc:
                reason = str(exc) if type(exc) is ValueError and token(str(exc)) else 'invalid_evidence'
                errors.append(dict(instance_id=instance, attempt=n, reason=reason))
                state = 'invalid'
                break
        if state == 'passed' and parent in plan['pending_review']:
            state = 'unreviewed'
        states[instance] = state
        by_parent[parent][state] += 1
    counts = Counter(states.values())
    passed = bool(context['candidate_sha256'] and not plan['pending_review']
                  and counts['passed'] == len(states) and states)
    return dict(**context, results_sha256=digest(raw_results), cases_passed=passed,
                formal_case_passed=False, summary=dict(counts),
                pending_review=plan['pending_review'], parents=dict(by_parent), instances=states,
                errors=errors)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest='action', required=True)
    plan = subs.add_parser('plan')
    plan.add_argument('--out', type=Path, required=True)
    plan.add_argument('--matrix', type=Path)
    plan.add_argument('--candidate-sha256', type=str.lower)
    check = subs.add_parser('evaluate')
    check.add_argument('--plan', type=Path, required=True)
    check.add_argument('--results', type=Path, required=True)
    check.add_argument('--out', type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.action == 'plan':
            matrix = read(args.matrix) if args.matrix else None
            result = make_plan(args.candidate_sha256, matrix)
            write_new(args.out, result)
            print(json.dumps(dict(**result['counts'], instances=len(result['instances']),
                                  pending_review=len(result['pending_review']))))
            return 0
        result = evaluate(args.plan, args.results)
        write_new(args.out, result)
        print(json.dumps(result['summary']))
        return 0 if result['cases_passed'] else 1
    except (OSError, ValueError) as exc:
        print(f'acceptance_cases: {exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
