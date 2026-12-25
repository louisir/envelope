"""Evidence callbacks for mixed_plan.run, without device or service operations.

The caller owns the exclusive lease and guard. Supply trusted callbacks:
identity() returns the verified role -> Contact.key_id map without waking
clients; events(roles) reads exactly those roles via acceptance_live.events;
audit(path, prior, expected) calls acceptance_live.audit(root, path, prior,
expected) and returns its result after exclusive creation of path. The after
phase starts only after the controller has finished measuring recovery.

The separate append-only digest files detect changed inputs. Archive them
independently. They do not authenticate a compromised host or recheck the
native signatures, physical stop, unlock, screens or timing.
"""
import hashlib
import json
import os
from pathlib import Path
import re

from . import mixed_backlog as backlog, mixed_plan

if __package__ == 'scripts.stage1':
    from ..acceptance_evidence import sha
else:
    from acceptance_evidence import sha


PRESTOP = 'prestop-events.json'


def _require(ok):
    if not ok:
        raise ValueError('inconsistent mixed capture')


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True,
                      separators=(',', ':')).encode()


def _file(directory, name):
    path = backlog.source(directory, name)
    _require(path == directory / name and path.stat().st_nlink == 1)
    return path


def _save(directory, name, value):
    data = _encode(value) + b'\n'
    with (directory / name).open('xb') as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    return _digest(data)


def verify_baseline(before, events, device_keys):
    """Check a fresh signed-result audit and complete pre-stop event history."""
    try:
        roles = backlog.ROLES
        _require(set(device_keys) == roles and len(set(device_keys.values())) == 4)
        _require(all(re.fullmatch('[0-9a-f]{32}', k) for k in device_keys.values()))
        inventory = backlog.archive.audit_inventory(before)
        backlog._audit_details(before, inventory)
        for field in ('ready_sha256', 'native_sha256'):
            backlog.archive.hash_value(before[field])
        _require(before['baseline_sha256'] is None and before['expected_count'] is None)
        _require(before['added'] == sorted(inventory) and before['observed_deliveries_verified'] is True)
        _require(before['changed'] == before['removed'] == before['regressions'] == [])
        _require(not before['replicas']['S1']['unresolved'])
        messages = backlog.history._messages(events, inventory)
        for role, rows in events.items():
            for row in rows:
                if row['type'] != 'send':
                    continue
                _require(row.get('ok', True) is True and row.get('direction', 'outgoing') == 'outgoing')
                _require(re.fullmatch('[0-9a-f]{32}', row['logical_message_id']))
                targets = messages[row['text']][2]
                _require(row['envelope_ids'] == {device_keys[d]: targets[d] for d in roles - {role}})
        devices = {d: backlog.history._observations(d, events[d], messages) for d in roles}
        _require(all(r['sent'] and r['incoming'] and r['mirrors'] for r in devices.values()))
        return dict(samples=len(messages), verified=len(inventory), devices=devices,
                    formal_case_passed=False, signatures_reverified=False)
    except Exception:
        raise ValueError('invalid mixed baseline') from None


class MixedCapture:
    """One instance per batch. A failed phase cannot be retried."""

    def __init__(self, batch, *, expected_sha256, device_keys, identity, events, audit, seal_dir=None):
        self.batch = Path(batch).absolute()
        self.seal_dir = (self.batch.with_name('sealed-' + self.batch.name) if seal_dir is None
                         else Path(seal_dir).absolute())
        self._pins = expected_sha256.copy()
        self._keys = device_keys.copy()
        self._identity, self._events, self._audit = identity, events, audit
        self._seals = {}
        self._next = 'claim'

    def _check(self):
        _require(self._identity() == self._keys)
        for directory, pins in ((self.batch, self._pins), (self.seal_dir, self._seals)):
            _require(backlog.local(directory) == directory and directory.is_dir())
            for name, digest in pins.items():
                _require(sha(_file(directory, name)) == digest)

    def _seal(self, phase):
        self._check()
        record = dict(schema_version=1, phase=phase, case=self.case, target=self.target,
                      batch=self.batch.name, run=self.batch.parent.name,
                      identity_sha256=_digest(_encode(self._keys)), input_sha256=self._pins,
                      previous_sha256=self._seals, formal_case_passed=False)
        name = phase + '.json'
        self._seals[name] = _save(self.seal_dir, name, record)
        self._check()

    def claim(self, batch, case, target):
        try:
            _require(self._next == 'claim')
            self._next = None
            _require(Path(batch).absolute() == self.batch)
            samples, _, _ = mixed_plan._preflight(self.batch, case, target, self._pins, self._keys)
            self.case, self.target, self._count = case, target, len(samples)
            _require(backlog.local(self.seal_dir) == self.seal_dir
                     and not self.seal_dir.is_relative_to(self.batch))
            self.seal_dir.mkdir()
            self._check()
            before = backlog.loads(_file(self.batch, 'before.json').read_bytes())
            events = self._events(tuple(sorted(backlog.ROLES)))
            verify_baseline(before, events, self._keys)
            _require(not any(r['text'] in samples for rows in events.values() for r in rows))
            self._pins[PRESTOP] = _save(self.batch, PRESTOP, events)
            self._seal('claim')
            self._next = 'pending'
            return True
        except Exception:
            self._next = None
            raise ValueError('mixed capture claim failed') from None

    def capture(self, phase):
        try:
            _require(phase in ('pending', 'after') and phase == self._next)
            self._next = None
            self._check()
            pending = phase == 'pending'
            names = backlog.PENDING_FILES if pending else backlog.FINAL_FILES
            audit_name, event_name = names[-2:]
            _require(not any((self.batch / n).exists() for n in backlog.FINAL_FILES if n not in self._pins))
            result = self._audit(self.batch / audit_name, self.batch / 'before.json', 3 * self._count)
            raw = _file(self.batch, audit_name).read_bytes()
            _require(backlog.archive.equal(result, backlog.loads(raw)))
            self._pins[audit_name] = _digest(raw)
            self._check()
            roles = backlog.ROLES - {self.target} if pending else backlog.ROLES
            rows = self._events(tuple(sorted(roles)))
            _require(isinstance(rows, dict) and set(rows) == roles)
            prefix_name = PRESTOP if pending else 'pending-events.json'
            prefix = backlog.loads(_file(self.batch, prefix_name).read_bytes())
            for role in roles:
                _require(backlog.archive.equal(prefix[role], rows[role][:len(prefix[role])]))
            if pending:
                rows = {**rows, self.target: prefix[self.target]}
            self._pins[event_name] = _save(self.batch, event_name, rows)
            self._seal(phase)
            verify = backlog.verify_pending if pending else backlog.analyze
            verify(self.batch, self.case, self.target, device_keys=self._keys,
                   expected_sha256={n: self._pins[n] for n in names})
            if pending:
                # A signed server receipt alone is not a client storage event.
                # verify_pending bound every send to its three envelopes. The
                # stopped recipient is still pending, so resolve by contact key.
                messages = {
                    r['text']: (d, r['logical_message_id'],
                                {peer: r['envelope_ids'][key] for peer, key in self._keys.items()
                                 if peer != d})
                    for d, items in rows.items() for r in items if r['type'] == 'send'
                }
                for role in roles:
                    backlog.history._observations(role, rows[role], messages)
                self._next = 'after'
            return {n: self._pins[n] for n in names[-2:]}
        except Exception:
            self._next = None
            raise ValueError('mixed capture failed') from None
