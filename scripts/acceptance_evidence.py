"""Offline, read-only acceptance collection and per-device delivery reconciliation.

No network, no vault unlock, no DB migration, no secret/plaintext export.
Inputs must be controlled test copies. A reconciliation result is not UI/device
acceptance and does not certify the integrity of an arbitrary database file.
"""
import argparse
import base64
import ctypes
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import sys
from datetime import datetime, timezone

BINDING = ('operation_id', 'sender_key_id', 'recipient_key_id', 'envelope_id', 'envelope_sha256', 'not_after')
CONTACT = ('version', 'display_name', 'signing_public', 'agreement_public', 'key_id')
RESULT = ('version', 'sender_key_id', 'recipient_key_id', 'envelope_id', 'envelope_sha256',
          'outcome', 'reason_code', 'received_at', 'result_id', 'result_sequence', 'signature')
RECEIPT_PUBLIC_KEYS = set(BINDING) | set(('protocol_version cluster_id control_generation config_epoch '
    'leader_term commit_index storage_state delivery_state replica_evidence staged_guard_revision node_id '
    'issuer_control_generation issuer_config_epoch proof_config expiry_evidence node_signature attempt_id '
    'actor_id logical_hash payload_hash node_incarnation signature business_nodes public_url signing_public '
    'control_node_ids issued_at expected_object_version expired_at').split())


def strict_pairs(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError('duplicate JSON member: ' + key)
        out[key] = value
    return out


def loads(text):
    return json.loads(text, object_pairs_hook=strict_pairs)


def read(path):
    return loads(Path(path).read_text(encoding='utf-8-sig'))


def write_new(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x', encoding='utf-8') as f:
        json.dump(value, f, ensure_ascii=False, indent=2)
        f.write('\n')


def sha(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for block in iter(lambda: f.read(1024*1024), b''):
            h.update(block)
    return h.hexdigest()


def pick(obj, fields):
    result = {key: obj[key] for key in fields if key in obj}
    if any(not isinstance(value, (str, int)) or isinstance(value, bool) for value in result.values()):
        raise ValueError('expected scalar public fields')
    return result


def public_receipt(obj):
    # Receipts contain nested public configurations/ACKs. Refuse unknown keys
    # instead of blindly exporting a possibly contaminated diagnostic object.
    if isinstance(obj, dict):
        if set(obj) - RECEIPT_PUBLIC_KEYS:
            raise ValueError('unknown field in public receipt')
        return {key: public_receipt(value) for key, value in obj.items()}
    if isinstance(obj, list):
        return [public_receipt(value) for value in obj]
    return obj


def binding(obj):
    b = pick(obj, BINDING)
    if set(b) != set(BINDING) or any(not isinstance(v, str) or not v for v in b.values()):
        raise ValueError('complete canonical-string envelope binding required')
    if not re.fullmatch(r'[1-9][0-9]{0,19}', b['not_after']) or int(b['not_after']) >= 2**64:
        raise ValueError('invalid deadline')
    encoded = b['envelope_sha256']
    raw = base64.urlsafe_b64decode(encoded + '='*((-len(encoded)) % 4))
    if len(raw) != 32 or base64.urlsafe_b64encode(raw).decode().rstrip('=') != encoded:
        raise ValueError('invalid ciphertext SHA256')
    return b


def key(b):
    return tuple(b[x] for x in ('sender_key_id', 'recipient_key_id', 'envelope_id'))


def merge_results(mail, detached, b):
    """Mirror the server's ordering when expiry adopts a quorum result."""
    if any(key(r) != key(b) or r['envelope_sha256'] != b['envelope_sha256']
           for r in (mail, detached) if r is not None):
        raise ValueError('result does not match mailbox binding')
    if mail is None or detached is None or mail == detached:
        return mail if mail is not None else detached
    earlier, later = sorted((mail, detached), key=lambda r: int(r['result_sequence']))
    if (earlier['outcome'] != 'deferred'
            or int(earlier['result_sequence']) >= int(later['result_sequence'])
            or earlier['result_id'] == later['result_id']):
        raise ValueError('mailbox and detached results disagree')
    return later


class NativeVerifier:
    """Use exactly the same Rust verifier as the clients; never trust a JSON flag."""
    def __init__(self, library):
        self.path = Path(library).resolve(strict=True)
        self.sha256 = sha(self.path)
        self.lib = ctypes.CDLL(str(self.path))
        self.lib.envelope_ffi_ha_v2.argtypes = [ctypes.c_char_p]
        self.lib.envelope_ffi_ha_v2.restype = ctypes.c_void_p
        self.lib.envelope_ffi_free_string.argtypes = [ctypes.c_void_p]
        self.lib.envelope_ffi_free_string.restype = None

    def call(self, **command):
        data = json.dumps(command, ensure_ascii=False, separators=(',', ':')).encode()
        if len(data) > 32*1024*1024:
            raise ValueError('proof too large')
        ptr = self.lib.envelope_ffi_ha_v2(data)
        if not ptr:
            raise ValueError('native proof verifier returned null')
        try:
            result = loads(ctypes.string_at(ptr).decode())
        finally:
            self.lib.envelope_ffi_free_string(ptr)
        if result.get('ok') is not True:
            raise ValueError('native proof rejected')
        return result['value']


def db_read(path):
    path = Path(path).resolve(strict=True)
    # Reject sidecars rather than silently ignore an uncheckpointed live WAL.
    # Export with the app/SQLite backup API, or stop/checkpoint the TEST instance.
    if any(Path(str(path)+suffix).exists() for suffix in ('-wal', '-shm', '-journal')):
        raise ValueError('use a consistent standalone test DB snapshot without live sidecars')
    connection = sqlite3.connect(path.as_uri()+'?mode=ro&immutable=1', uri=True)
    connection.row_factory = sqlite3.Row
    connection.execute('PRAGMA query_only=ON')
    connection.execute('BEGIN')
    return path, connection


def collect(kind, database, source_id, run_id, case_instance):
    if not all((source_id, run_id, case_instance)):
        raise ValueError('source, run and case labels required')
    path, db = db_read(database)
    before = sha(path)
    records = []
    try:
        if kind == 'server':
            meta = dict(db.execute('SELECT schema_version,identity_json,applied_index FROM ha_meta WHERE singleton=1').fetchone())
            if meta['schema_version'] != 2:
                raise ValueError('unsupported server schema')
            identity = loads(meta['identity_json'])
            contacts = {}
            for row in db.execute("SELECT value FROM ha_objects WHERE kind='contact'"):
                c = loads(row['value'])
                contacts[c['key_id']] = pick(c, CONTACT)
            # A directory-only device can finish delivery before it ever
            # registers a route. Retain the public key for historical proofs.
            for row in db.execute("SELECT value FROM ha_objects WHERE kind='device_member'"):
                c = loads(row['value'])['certificate']['device_contact']
                contacts.setdefault(c['key_id'], pick(c, CONTACT))
            detached = {}
            for row in db.execute("SELECT value FROM ha_objects WHERE kind='recipient_result'"):
                r = loads(row['value'])
                if key(r['result']) in detached:
                    raise ValueError('duplicate detached result')
                detached[key(r['result'])] = r
            for row in db.execute("SELECT object_key,version,terminal,value FROM ha_objects WHERE kind='mailbox' ORDER BY object_key"):
                mail = loads(row['value'])
                b = binding(mail['binding'])
                detached_result = detached.get(key(b), {}).get('result')
                result = merge_results(mail.get('result'), detached_result, b)
                c = contacts.get(b['recipient_key_id']) or detached.get(key(b), {}).get('recipient_contact')
                observed = result['outcome'] if result else 'pending'
                if mail['expired'] and observed not in ('delivered', 'rejected'):
                    observed = 'expired'
                records.append({'binding': b, 'logical_message_id': None,
                    'observed_state': observed,
                    'result': pick(result, RESULT) if result else None, 'contact': pick(c, CONTACT) if c else None,
                    'receipt': None, 'object_version': row['version'], 'terminal': bool(row['terminal'])})
            scope = {'cluster_id': identity['cluster_id'], 'node_id': identity['node_id'],
                     'control_generation': str(identity['control_generation']), 'node_incarnation': identity['node_incarnation'],
                     'applied_index': str(meta['applied_index'])}
        else:
            # This accepts only an explicitly supplied decrypted TEST snapshot;
            # it does not extract a key, decrypt SQLCipher, or claim F6 passed.
            scope = {'cluster_id': None, 'sqlcipher_device_verified': False}
            for row in db.execute('SELECT * FROM relay_ha_outbox ORDER BY sender_key_id,recipient_key_id,envelope_id'):
                row = dict(row)
                b = binding({**pick(row, BINDING), 'not_after': str(row['not_after'])})
                c = db.execute('SELECT value FROM metadata WHERE key=?', ('relay_ha_contact:'+b['recipient_key_id'],)).fetchone()
                result = loads(row['result_evidence_json']) if row.get('result_evidence_json') else None
                if scope['cluster_id'] not in (None, row['cluster_id']):
                    raise ValueError('mixed clusters in client snapshot')
                scope['cluster_id'] = row['cluster_id']
                records.append({'binding': b, 'logical_message_id': row['logical_message_id'],
                    'observed_state': row['delivery_state'], 'result': pick(result, RESULT) if result else None,
                    'contact': pick(loads(c['value']), CONTACT) if c else None,
                    'receipt': public_receipt(loads(row['storage_evidence_json'])) if row.get('storage_evidence_json') else None})
    finally:
        db.close()
    if sha(path) != before:
        raise ValueError('input snapshot changed during collection')
    return {'schema_version': 1, 'run_id': run_id, 'case_instance': case_instance, 'source_id': source_id,
            'source_kind': kind+'_sqlite_snapshot', 'source_sha256': before,
            'collected_at': datetime.now(timezone.utc).isoformat(), 'scope': scope, 'records': records,
            'limitations': ['offline snapshot; no current leadership/freshness assertion',
                'local applied row alone does not prove replicated or Delivered',
                'server cannot decode root account/logical ID from opaque body',
                'no UI observation or device-storage certification']}


def changes_since(current, baseline):
    """Keep new/changed rows, so unrelated historical mail cannot become this case's evidence."""
    for field in ('schema_version', 'run_id', 'case_instance', 'source_id', 'source_kind'):
        if current.get(field) != baseline.get(field):
            raise ValueError('baseline collection scope mismatch')
    for field in ('cluster_id', 'control_generation', 'node_id', 'node_incarnation'):
        # Android snapshots infer the cluster from outbox rows. A clean
        # pre-send baseline has no rows from which to read that value.
        if (field == 'cluster_id' and current.get('source_kind') == 'android_sqlite_snapshot'
                and not baseline['records'] and baseline['scope'].get(field) is None):
            continue
        if current['scope'].get(field) != baseline['scope'].get(field):
            raise ValueError('baseline identity scope mismatch')
    if baseline.get('baseline_sha256'):
        raise ValueError('baseline must be a full inventory, not an earlier delta')
    old = {key(binding(row['binding'])): row for row in baseline['records']}
    new = {key(binding(row['binding'])): row for row in current['records']}
    if len(old) != len(baseline['records']) or len(new) != len(current['records']):
        raise ValueError('duplicate rows in inventory')
    result = dict(current)
    result['records'] = [row for k, row in new.items() if old.get(k) != row]
    result['removed_bindings'] = [row['binding'] for k, row in old.items() if k not in new]
    result['inventory_counts'] = {'before': len(old), 'after': len(new), 'changed_or_new': len(result['records'])}
    return result


def valid_label(value):
    return isinstance(value, str) and bool(value.strip())


def valid_scope(document):
    return (type(document.get('schema_version')) is int and document['schema_version'] == 1
            and all(valid_label(document.get(field)) for field in ('run_id', 'case_instance')))


def consistent_results(results):
    """Allow replicas at different deferred revisions, with at most one final result."""
    sequences, ids = {}, set()
    for result in results:
        sequence = int(result['result_sequence'])
        if sequence in sequences:
            if sequences[sequence] != result:
                return False
            continue
        if result['result_id'] in ids:
            return False
        ids.add(result['result_id'])
        sequences[sequence] = result
    return all(sequences[s]['outcome'] == 'deferred' for s in sorted(sequences)[:-1])


def reconcile(expected, actuals, native, trust=None):
    if not valid_scope(expected) or not valid_label(expected.get('cluster_id')):
        raise ValueError('run, case and cluster scope required')
    rows = expected.get('deliveries')
    if not isinstance(rows, list) or not rows:
        raise ValueError('empty expected set cannot pass')
    targets = {}
    for row in rows:
        b = binding(row['binding'])
        if key(b) in targets:
            raise ValueError('duplicate expected device delivery')
        if not all(valid_label(row.get(field)) for field in ('logical_message_id', 'source_account_id', 'recipient_account_id')):
            raise ValueError('expected logical ID and root account mapping required')
        sources = row.get('required_sources', [])
        if not isinstance(sources, list) or not all(map(valid_label, sources)) or len(set(sources)) != len(sources):
            raise ValueError('required_sources must list distinct source labels')
        if row.get('required_outcome') not in ('delivered', 'rejected', 'expired', 'pending', 'deferred'):
            raise ValueError('explicit required_outcome required')
        if row.get('required_storage', 'none') not in ('none', 'staged_single', 'replicated'):
            raise ValueError('invalid required_storage')
        targets[key(b)] = row
    if trust:
        native.call(op='verify_config', config=trust['config'], admin_public=trust['admin_public'], now=trust['verification_time_ms'])
        if trust['config']['cluster_id'] != expected['cluster_id']:
            raise ValueError('trust cluster mismatch')
    found, verified_results, issues, source_ids = {}, {}, [], set()
    for document in actuals:
        if not valid_scope(document) or any(document.get(f) != expected[f] for f in ('run_id', 'case_instance')):
            raise ValueError('actual run/case mismatch')
        source = document['source_id']
        if not valid_label(source) or source in source_ids:
            raise ValueError('unique nonempty source labels required')
        source_ids.add(source)
        if document['scope']['cluster_id'] != expected['cluster_id']:
            raise ValueError('actual cluster mismatch')
        for removed in document.get('removed_bindings', []):
            issues.append({'type': 'record_removed_since_baseline', 'source': source, 'binding': binding(removed)})
        seen = set()
        for record in document['records']:
            b = binding(record['binding']); k = key(b)
            if k in seen:
                issues.append({'type': 'duplicate_in_source', 'source': source, 'binding': b})
            seen.add(k)
            if k not in targets:
                issues.append({'type': 'unexpected_delivery', 'source': source, 'binding': b})
                continue
            want = targets[k]
            if b != want['binding'] or record.get('logical_message_id') not in (None, want['logical_message_id']):
                issues.append({'type': 'binding_or_logical_conflict', 'source': source, 'binding': b})
                continue
            proof = {'source': source, 'outcome': None, 'storage': None, 'pre_expiry_delivery': False}
            try:
                if record.get('result') is not None:
                    if not record.get('contact'):
                        raise ValueError('missing public recipient contact')
                    r = native.call(op='verify_result', result=record['result'], contact=record['contact'], binding=b)
                    verified_results.setdefault(k, []).append(r)
                    proof['outcome'] = r['outcome']
                    proof['pre_expiry_delivery'] = r['outcome'] == 'delivered' and int(r['received_at']) < int(b['not_after'])
                    if r['outcome'] == 'delivered' and not proof['pre_expiry_delivery']:
                        raise ValueError('delivery is outside the fixed deadline')
                if record.get('receipt') is not None:
                    if not trust:
                        raise ValueError('receipt requires pinned administrator trust')
                    r = native.call(op='verify_receipt', receipt=record['receipt'], binding=b,
                                    config=trust['config'], admin_public=trust['admin_public'])
                    proof['storage'] = r['storage_state']
                    if r['delivery_state'] == 'expired' and not proof['pre_expiry_delivery']:
                        if proof['outcome'] == 'rejected':
                            raise ValueError('rejection conflicts with expiry')
                        proof['outcome'] = 'expired'
            except ValueError:
                issues.append({'type': 'invalid_or_unverifiable_proof', 'source': source, 'binding': b})
                continue
            found.setdefault(k, []).append(proof)
    outcomes = []
    for k, want in targets.items():
        proofs = found.get(k, [])
        missing = []
        if not proofs:
            missing.append('delivery_not_observed')
        if not consistent_results(verified_results.get(k, [])):
            missing.append('conflicting_signed_result_history')
        need = want['required_outcome']
        if need in ('delivered', 'rejected', 'expired', 'deferred') and not any(p['outcome'] == need for p in proofs):
            missing.append('verified_'+need+'_proof')
        if need == 'pending':
            # Absence of a result in a local snapshot does not prove global pending.
            missing.append('authoritative_pending_not_supported_by_offline_collector')
        terminals = {p['outcome'] for p in proofs if p['outcome'] in ('delivered', 'rejected', 'expired')}
        if terminals == {'delivered', 'expired'} and any(p['pre_expiry_delivery'] for p in proofs):
            terminals.remove('expired')
            if need == 'expired':
                missing.append('pre_expiry_recipient_delivery_takes_precedence')
        if len(terminals) > 1:
            missing.append('conflicting_terminal_proofs')
        if need == 'deferred' and terminals:
            missing.append('deferred_superseded_by_terminal_proof')
        storage = want.get('required_storage', 'none')
        allowed = {'replicated'} if storage == 'replicated' else {'staged_single', 'replicated'}
        if storage != 'none' and not any(p['storage'] in allowed for p in proofs):
            missing.append('verified_'+storage+'_storage_proof')
        for source in want.get('required_sources', []):
            if not any(p['source'] == source for p in proofs):
                missing.append('source:'+source)
        outcomes.append({'binding': want['binding'], 'logical_message_id': want['logical_message_id'],
                         'source_account_id': want['source_account_id'], 'recipient_account_id': want['recipient_account_id'],
                         'matched': not missing, 'missing': missing, 'proof_sources': proofs})
    passed = not issues and all(r['matched'] for r in outcomes)
    return {'schema_version': 1, 'run_id': expected['run_id'], 'case_instance': expected['case_instance'],
            'delivery_reconciliation_passed': passed, 'formal_case_passed': False,
            'expected_count': len(rows), 'matched_count': sum(r['matched'] for r in outcomes),
            'issues': issues, 'deliveries': outcomes, 'verifier_sha256': native.sha256,
            'limitations': ['expected account/device mapping is operator supplied, not roster membership verification',
                'signature proves recipient statement, not UI visibility or physical device durability',
                'offline proof verification does not prove fresh leadership or bound timing',
                'contact merge, dedup business application, and F6 require separate evidence']}


def init_run(plan, destination, run_id, candidate):
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,80}', run_id):
        raise ValueError('run ID must be a safe portable label')
    destination = Path(destination)
    if destination.exists():
        raise ValueError('run directory already exists')
    text = Path(plan).read_text(encoding='utf-8')
    cases = re.findall(r'^### (MD-\d{2}) (.+)$', text, flags=re.M)
    if len(cases) != 40 or len({x[0] for x in cases}) != 40:
        raise ValueError('expected exactly 40 unique MD parent cases')
    write_new(destination/'run.json', {'schema_version': 1, 'run_id': run_id, 'candidate_id': candidate,
        'status': 'preparation_only', 'plan_sha256': sha(plan), 'operator': None, 'reviewer': None,
        'started_at': None, 'finished_at': None, 'devices': [], 'cluster': None, 'public_trust_hashes': {},
        'networks': [], 'supported_platforms': [], 'known_blockers': ['release packages not frozen',
            'servers/devices not assigned', 'F1-F6 product fixtures incomplete'],
        'secret_material': 'store separately; never enter recovery phrases, private keys or unlock codes here'})
    index = []
    for cid, title in cases:
        record = {'schema_version': 1, 'run_id': run_id, 'parent_case': cid, 'title': title,
            'status': 'not_executed', 'needs_instance_expansion': True, 'instances': [],
            'required_instance_fields': ['instance_id', 'platform', 'direction', 'network', 'fault_point',
                'package_hashes', 'configuration_hashes', 'steps', 'expected_file', 'actual_files',
                'result', 'defects', 'operator', 'reviewer', 'started_at', 'finished_at']}
        write_new(destination/cid/'record.json', record)
        write_new(destination/cid/'expected.template.json', {'schema_version': 1, 'run_id': run_id,
            'case_instance': None, 'cluster_id': None, 'deliveries': [],
            'status': 'template_not_evidence'})
        index.append({'case': cid, 'title': title, 'status': 'not_executed', 'instances': 0})
    write_new(destination/'summary/cases.json', {'parents': index, 'formal_pass_count': 0,
                                              'coverage_ready': False, 'instances_must_be_expanded': True})
    for name in ('baseline', 'engineering', 'topology', 'defects'):
        (destination/name).mkdir()
    write_new(destination/'topology/requirements.json', {
        'status': 'awaiting_resources',
        'servers': [{'id': n, 'roles': ['etcd']+(['business_replica'] if n != 'Q' else []),
                     'host': None, 'failure_domain': None, 'os_arch': None, 'cpu_ram': None,
                     'free_disk_bytes': None, 'test_domain': None, 'access_profile_reference': None}
                    for n in ('S1', 'S2', 'Q')],
        'devices': [{'id': n, 'platform': platform, 'dedicated_test_device': None,
                     'model_os_version': None, 'serial_digest': None, 'network': None, 'operator': None}
                    for n, platform in [('U-A','Android ARM64'),('V-A','Android ARM64'),('U-W','Windows x64'),('V-W','Windows x64')]],
        'network_checks': {'internal_etcd_mtls_2379_2380': None, 'replica_mtls_19444': None,
                           'client_https_443_wifi_and_cellular': None, 'production_destinations_blocked': None},
        'load_resources': {'measured_database_growth_per_delivery': None, 'etcd_budget_and_alerts': None,
                           'database_budget_and_free_space': None},
        'notes': ['Use access-profile references, never paste passwords/private keys.',
                  'Two Windows environments may include a clean VM; HA fault domains must be independent.',
                  'Android minSdk=24 is a build lower bound, not proof all API>=24 devices are supported.']})
    return {'run_id': run_id, 'parents': len(cases), 'formal_pass_count': 0}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    p = sub.add_parser('init-run')
    for flag in ('plan', 'out', 'run-id', 'candidate'):
        p.add_argument('--'+flag, required=True)
    p = sub.add_parser('collect')
    p.add_argument('--kind', choices=['server', 'android'], required=True)
    for flag in ('database', 'source-id', 'run-id', 'case-instance', 'out'):
        p.add_argument('--'+flag, required=True)
    p.add_argument('--baseline', help='prior full collection for this source/run/case; report all new/changed rows and removals')
    p = sub.add_parser('reconcile')
    p.add_argument('--expected', required=True)
    p.add_argument('--actual', nargs='+', required=True)
    p.add_argument('--native', required=True)
    p.add_argument('--trust')
    p.add_argument('--out', required=True)
    args = parser.parse_args()
    try:
        if args.command == 'init-run':
            result = init_run(args.plan, args.out, args.run_id, args.candidate)
        elif args.command == 'collect':
            result = collect(args.kind, args.database, args.source_id, args.run_id, args.case_instance)
            if args.baseline:
                result = changes_since(result, read(args.baseline))
                result['baseline_sha256'] = sha(args.baseline)
            write_new(args.out, result)
            result = {'records': len(result['records']), 'source_sha256': result['source_sha256'], 'output': args.out}
        else:
            result = reconcile(read(args.expected), [read(p) for p in args.actual], NativeVerifier(args.native), read(args.trust) if args.trust else None)
            result['input_sha256'] = {str(Path(p).resolve()): sha(p) for p in [args.expected, *args.actual, *([args.trust] if args.trust else [])]}
            write_new(args.out, result)
            print(json.dumps({'delivery_reconciliation_passed': result['delivery_reconciliation_passed'], 'matched': result['matched_count'], 'expected': result['expected_count']}, ensure_ascii=False))
            return 0 if result['delivery_reconciliation_passed'] else 1
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except (ValueError, OSError, KeyError, TypeError, sqlite3.Error) as e:
        # Do not print raw JSON/DB values: a malformed input may contain secrets.
        print('ERROR: '+type(e).__name__+'; validate input schema/scope and consistent test snapshot (no output accepted)', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
