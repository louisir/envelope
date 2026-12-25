"""Evidence controller for fresh, single-owner four-device mailbox sessions.

The trusted outer session owns the deployment, exclusive lock and transport.
guard() must explicitly return True for a valid lease, capacity and window.
read_log(role, name) must return exact bytes from the same isolated client.
Only explicitly absent pre-creation logs may be represented by b''.
Never dispatch or retry a business command here. Capture outside timing windows.
"""
import hashlib
import json
import os
from pathlib import Path
import re

if __package__ == 'scripts.stage1':
    from .. import acceptance_live_archive as archive, acceptance_replica_audit as replica
    from .. import acceptance_read_ledger as ledger
    from ..acceptance_evidence import loads, sha
else:
    import acceptance_live_archive as archive
    import acceptance_replica_audit as replica
    import acceptance_read_ledger as ledger
    from acceptance_evidence import loads, sha
from .mixed_backlog import _audit_details


ROLES = frozenset(ledger.ROLES)
LOGS = ('events.jsonl', 'read-sync.jsonl')
require = ledger.require


def digest(data):
    return hashlib.sha256(data).hexdigest()


def cursor(raw):
    require(type(raw) is bytes and (not raw or raw.endswith(b'\n')), 'partial_log')
    return dict(offset=len(raw), sha256=digest(raw))


def suffix(raw, start, last):
    for pin in (start, last):
        require(cursor(raw[:pin['offset']]) == pin, 'truncated_or_rewritten_log')
    lines = raw[start['offset']:].decode('utf8').split('\n')
    require(lines[-1] == '', 'partial_log')
    rows = [loads(line) for line in lines[:-1]]
    require(all(isinstance(row, dict) for row in rows), 'invalid_event')
    return rows


def observations(events, keys, plan, offline):
    """Require exact staged-to-stored ID links, independently of display timing."""
    expected, seen, observed = {}, set(), set()
    for sender, rows in events.items():
        for row in rows:
            require(row.get('text') in plan, 'unexpected_event')
            if row['type'] != 'send':
                continue
            require(row.get('ok', True) is True and plan[row['text']] == sender, 'wrong_source')
            for role in ROLES - {sender}:
                eid = row['envelope_ids'][keys[role]]
                require(eid not in expected, 'reused_envelope')
                expected[eid] = (role, row['text'], row['logical_message_id'],
                                 'outgoing' if role[0] == sender[0] else 'incoming')
    for role, rows in events.items():
        for row in rows:
            kind = row['type']
            if kind == 'send':
                continue
            eid = row['envelope_id']
            phone = role in archive.PHONES
            allowed = ('stored', 'ack', 'visible', 'receive') if phone else ('visible', 'receive')
            require(kind in allowed and role != offline and (eid, kind) not in seen
                    and expected.get(eid) == (role, row['text'], row['logical_message_id'], row['direction']),
                    'duplicate_or_unbound_receipt')
            seen.add((eid, kind))
            if kind == ('stored' if phone else 'receive'):
                require(type(row.get('stored_ms')) is int and row['stored_ms'] > 0, 'missing_store_time')
                observed.add(eid)
    require(observed == {eid for eid, meta in expected.items() if meta[0] != offline},
            'missing_client_commit')


class MailboxController:
    def __init__(self, folder, *, ready, native, candidate_sha256, keys, samples,
                 guard, read_log, offline=None, previous=None):
        self.folder = Path(folder)
        self.ready, self.native = Path(ready), Path(native)
        self.guard, self.read_log = guard, read_log
        self.keys, self.samples = dict(keys), dict(samples)
        self.offline = offline
        self.previous = previous  # (previous folder, externally retained final report digest)
        self.pins = {}
        self.phase = 'new'
        self.candidate = archive.hash_value(candidate_sha256)
        require(set(keys) == ROLES and len(set(keys.values())) == 4 and all(
            re.fullmatch('[a-f0-9]{32}', k) for k in keys.values()), 'invalid_keys')
        require(offline is None or (offline in ROLES and samples and offline not in samples.values()),
                'invalid_offline_target')
        require(all(role in ROLES and re.fullmatch('LAB[A-Za-z0-9_-]{1,96}', text)
                    for text, role in samples.items()), 'invalid_plan')

    def _save(self, name, value):
        raw = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode() + b'\n'
        with (self.folder / name).open('xb') as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        self.pins[name] = digest(raw)

    def _verify(self):
        require(self.guard() is True, 'unsafe_session')
        require(sha(self.ready) == self.ready_hash and sha(self.native) == self.native_hash,
                'changed_lab_inputs')
        for name, pin in self.pins.items():
            path = self.folder / name
            require(path.resolve(strict=True) == path and path.stat().st_nlink == 1 and sha(path) == pin,
                    'changed_capture')

    def _logs(self, skip=None):
        logs = {}
        for role in sorted(ROLES):
            if role == skip:
                continue  # Never wake or query the disconnected client.
            for name in LOGS:
                require(self.guard() is True, 'unsafe_session')
                logs[role, name] = self.read_log(role, name)
        return logs

    def _sample(self, stage, skip=None):
        raw = self._logs(skip)
        cursors = {f'{role}/{name}': cursor(data) for (role, name), data in raw.items()}
        self._verify()
        prior = None if stage == 'before' else self.folder / 'before.json'
        result = replica.audit(self.ready, self.native, prior, device_keys=self.keys)
        require(result['ready_sha256'] == self.ready_hash and
                result['native_sha256'] == self.native_hash, 'changed_lab_inputs')
        require(self.guard() is True, 'unsafe_session')
        self._save(stage + '.json', result)
        self._save(stage + '-offsets.json', cursors)
        require(raw == self._logs(skip), 'unstable_capture')
        return result, raw, cursors

    def _continuity(self, inventory, baseline, cursors):
        if self.previous is None:
            require(not self.samples and not inventory and
                    all(not pin['offset'] for pin in cursors.values()), 'fresh_zero_required')
            return
        directory, expected = self.previous
        directory = Path(directory)
        require(directory.is_absolute() and directory.resolve(strict=True) == directory
                and directory != self.folder, 'bad_predecessor')

        def read_pinned(name, pin):
            path = directory / name
            require(path.resolve(strict=True) == path and path.stat().st_nlink == 1,
                    'bad_predecessor_file')
            data = path.read_bytes()
            require(digest(data) == archive.hash_value(pin), 'changed_predecessor')
            return loads(data)

        report = read_pinned('after-report.json', expected)
        require(report['phase'] in ('closed', 'zero'), 'unfinished_predecessor')
        sources = report['sources_sha256']
        plan = read_pinned('plan.json', sources['plan.json'])
        prior = read_pinned('after.json', sources['after.json'])
        offsets = read_pinned('after-offsets.json', sources['after-offsets.json'])
        require(plan['candidate_sha256'] == self.candidate and
                plan['role_map_sha256'] == replica.fingerprint(self.keys) and
                prior['ready_sha256'] == self.ready_hash and prior['native_sha256'] == self.native_hash
                and prior['observed_at_ms'] <= baseline['observed_at_ms']
                and prior['replicas']['S1']['applied_index'] <= baseline['replicas']['S1']['applied_index']
                and prior['replicas']['S1']['binding_set_sha256'] == baseline['replicas']['S1']['binding_set_sha256']
                and ledger.inventory(prior) == inventory and offsets == cursors, 'unaccounted_gap')

    def begin(self):
        require(self.phase == 'new', 'already_claimed')
        self.phase = 'failed'
        require(self.guard() is True, 'unsafe_session')
        require(self.folder.is_absolute() and self.folder.resolve() == self.folder, 'bad_batch_path')
        self.folder.mkdir(exist_ok=False)
        self.ready_hash, self.native_hash = sha(self.ready), sha(self.native)
        self._save('plan.json', dict(samples=self.samples, offline=self.offline,
                                     previous_sha256=archive.hash_value(self.previous[1]) if self.previous else None,
                                     ready_sha256=self.ready_hash, native_sha256=self.native_hash,
                                     candidate_sha256=self.candidate, role_map_sha256=replica.fingerprint(self.keys)))
        baseline, _, cursors = self._sample('before')
        inventory = archive.audit_inventory(baseline)
        _audit_details(baseline, inventory)
        archive.hash_value(baseline['native_sha256'])
        archive.hash_value(baseline['ready_sha256'])
        require(baseline['baseline_sha256'] is None and baseline['expected_count'] is None
                and baseline['added'] == sorted(inventory)
                and baseline['observed_deliveries_verified'] is bool(inventory)
                and not any(baseline[k] for k in ('changed', 'removed', 'regressions'))
                and not baseline['replicas']['S1']['unresolved'], 'unclean_baseline')
        for row in inventory.values():
            archive.hash_value(row['binding_sha256'])
        self._continuity(inventory, baseline, cursors)
        self.before, self.start, self.last = baseline, cursors, cursors
        self._verify()
        self.phase = 'started'
        return dict(self.pins)

    def checkpoint(self):
        require(self.offline is not None and self.phase == 'started', 'invalid_checkpoint')
        return self._capture(self.offline)

    def finish(self):
        require(self.phase == ('waiting' if self.offline else 'started'), 'bad_phase')
        return self._capture(None)

    def _capture(self, skip):
        self.phase = 'failed'  # A failed capture can never be retried as a clean batch.
        self._verify()
        plan = loads((self.folder/'plan.json').read_bytes())
        require(plan['samples'] == self.samples and plan['offline'] == self.offline and
                plan['candidate_sha256'] == self.candidate and
                plan['role_map_sha256'] == replica.fingerprint(self.keys), 'changed_plan')
        stage = 'pending' if skip else 'after'
        result, raw, cursors = self._sample(stage, skip)
        prior = self.before['replicas']['S1']['inventory']
        current = archive.delta(self.before, result, prior, self.pins['before.json'], None)
        head, binding = _audit_details(result, current)
        require(not result['removed'] and not result['changed'] and
                result['observed_at_ms'] >= self.before['observed_at_ms'], 'history_changed')
        for row in current.values():
            archive.hash_value(row['binding_sha256'])
        events, controls = {}, {}
        for role in sorted(ROLES):
            for name, target in zip(LOGS, (events, controls)):
                key = f'{role}/{name}'
                target[role] = [] if role == skip else suffix(raw[role, name], self.start[key], self.last[key])
        if not self.samples:
            require(not result['added'] and not any(events.values()) and not any(controls.values())
                    and binding == self.before['replicas']['S1']['binding_set_sha256']
                    and head == self.before['replicas']['S1']['applied_index'], 'nonempty_preflight')
            summary = dict(phase='zero', observed_envelopes=0, formal_case_passed=False)
        else:
            require(head > self.before['replicas']['S1']['applied_index'], 'stale_head')
            summary = ledger.reconcile(self.samples, events, controls, self.before, result,
                                       waiting_for=skip, device_keys=self.keys)
            observations(events, self.keys, self.samples, skip)
        if skip:
            require(summary['pending_business'] == len(self.samples), 'wrong_pending_count')
            self.waiting = result
            self.last = {**self.start, **cursors}
        elif self.offline:
            transition = self.waiting['replicas']['S1']
            require(head > transition['applied_index'] and
                    result['observed_at_ms'] >= self.waiting['observed_at_ms'], 'stale_recovery')
            for eid, old in transition['inventory'].items():
                new = current.get(eid)
                require(new and (old == new if old['verified_delivered'] else
                        new['binding_sha256'] == old['binding_sha256'] and
                        new['sender'] == old['sender'] and new['recipient'] == old['recipient']
                        and new['verified_delivered'] is True), 'replaced_or_missing_original')
        # Keep the offset hashes on failure. Never copy unvalidated payloads
        # or arbitrary client diagnostics into the portable evidence bundle.
        fields = {'type', 'text', 'logical_message_id', 'envelope_id',
                  'envelope_ids', 'direction', 'stored_ms', 'ok'}
        reduced = {}
        for role, rows in events.items():
            reduced[role] = []
            for row in rows:
                allowed = fields - ({'direction', 'envelope_id', 'stored_ms'}
                                    if row['type'] == 'send' else {'envelope_ids', 'ok'})
                require('stored_ms' not in row or type(row['stored_ms']) is int, 'bad_time')
                reduced[role].append({k: row[k] for k in sorted(allowed & row.keys())})
        self._verify()
        self._save(stage + '-events.json', reduced)
        self._save(stage + '-reads.json', controls)
        self._save(stage + '-report.json', dict(summary, sources_sha256=dict(self.pins)))
        self._verify()
        self.phase = 'waiting' if skip else summary['phase']
        return summary, dict(self.pins)
