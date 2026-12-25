"""Join one in-flight lab command to its sender log and two online peers.

This is a dispatch guard. The pending and final signed inventory audits remain
mandatory. A missing or uncertain response must never cause a second send.
"""
from collections import Counter
import re

from .. import acceptance_live_monotonic as mono
from ..acceptance_evidence import loads
from ..acceptance_live_archive import equal
from ..acceptance_live_report import distribution
from ..acceptance_live_stalls import require


ROLES = {'U-W', 'V-W', 'U-A', 'V-A'}


def read_tail(raw, *, truncated=False):
    """Only complete lines are attributable to a published event."""
    require(isinstance(raw, bytes))
    lines = raw.split(b'\n')[:-1]
    if truncated:
        # The initial byte offset can be in the middle of a UTF-8 character.
        lines = lines[1:]
    rows = [loads(line) for line in lines if line.strip()]
    require(all(isinstance(r, dict) and r.get('text', '').startswith('LAB') for r in rows))
    return rows


def receipt(role, source, row, command, keys, session):
    require(row['logical_message_id'] == command['logical_message_id'])
    require(row['envelope_id'] == command['envelope_ids'][keys[role]])
    require(row['mono_session'] == session)
    require(row['direction'] == ('outgoing' if role[0] == source[0] else 'incoming'))
    require(mono.valid_time(row['stored_mono_ms']))
    if row['type'] in ('ack', 'receive'):
        require(mono.valid_time(row['ack_mono_ms']) and row['ack_mono_ms'] >= row['stored_mono_ms'])


def confirm(source, target, marker, command, tails, keys, sessions):
    """Return the original send event only after both peers confirm it."""
    online = ROLES - {target}
    require(target in ROLES and source in online and set(tails) == online == set(sessions))
    require(set(keys) == ROLES and len(set(keys.values())) == 4)
    require(command['ok'] is True and command['text'] == marker and command['type'] == 'send')
    require(command['mono_session'] == sessions[source])
    require(set(command['envelope_ids']) == set(keys.values()) - {keys[source]})
    require(len(set(command['envelope_ids'].values())) == 3)
    fields = ('click_mono_ms', 'feedback_mono_ms', 'queued_mono_ms')
    require(all(mono.valid_time(command[k]) for k in fields))
    require(command['click_mono_ms'] <= min(command[k] for k in fields[1:]))
    # The phone's command reply also has transport metadata. The actual
    # event is the subset emitted to events.jsonl before the reply.
    send = None
    confirmed = set()
    ids = set(command['envelope_ids'].values())
    for role, tail in tails.items():
        for prior in tail:
            if prior['text'] != marker:
                require(prior.get('logical_message_id') != command['logical_message_id'])
                require(prior.get('envelope_id') not in ids)
                require(ids.isdisjoint(prior.get('envelope_ids', {}).values()))
        rows = [r for r in tail if r['text'] == marker]
        kinds = Counter(r['type'] for r in rows)
        require(all(n == 1 for n in kinds.values()))
        if role == source:
            if rows:
                require(kinds == {'send': 1})
                send = rows[0]
                require(all(equal(send[k], command[k]) for k in send))
                require(all(k in send for k in (*fields, 'mono_session', 'logical_message_id', 'envelope_ids')))
            continue
        phone = role.endswith('-A')
        allowed = {'visible', 'receive', 'stored', 'ack'} if phone else {'visible', 'receive'}
        require(kinds.keys() <= allowed)
        for row in rows:
            receipt(role, source, row, command, keys, sessions[role])
        require(len({r['stored_mono_ms'] for r in rows}) <= 1)
        if ({'stored', 'ack'} if phone else {'receive'}) <= kinds.keys():
            confirmed.add(role)
    if send is None or confirmed != online - {source}:
        return None
    return send, confirmed


def automatic_rows(target, samples, commands, rows, keys, *, require_ack=True):
    """Validate the pre-chat snapshot independently of later clock probes."""
    require(target in {'U-A', 'V-A'} and len(samples) in (120, 220))
    require(set(samples) == set(commands) and target not in samples.values())
    require(set(keys) == ROLES and len(set(keys.values())) == 4)
    logical, used, batches = set(), set(), set()
    for marker, source in samples.items():
        match = re.fullmatch(r'LAB([A-Z0-9]{2,16})-[0-9]{3}-([UV]-[AW])', marker)
        require(match is not None and match[2] == source and source in ROLES)
        batches.add(match[1])
        command = commands[marker]
        require(command['type'] == 'send' and command['text'] == marker)
        require(command['logical_message_id'] not in logical)
        logical.add(command['logical_message_id'])
        require(set(command['envelope_ids']) == set(keys.values()) - {keys[source]})
        ids = set(command['envelope_ids'].values())
        require(len(ids) == 3 and used.isdisjoint(ids))
        used.update(ids)
    require(len(batches) == 1)
    expected = {command['envelope_ids'][keys[target]] for command in commands.values()}
    require(len(expected) == len(commands))
    sessions = {r['mono_session'] for r in rows if r.get('text') in samples}
    require(len(sessions) == 1)
    session = sessions.pop()
    require(re.fullmatch('[a-f0-9]{32}', session))
    kinds, stored, latest = set(), {}, 0
    for row in rows:
        if row.get('text') not in samples:
            require(row.get('envelope_id') not in used and row.get('logical_message_id') not in logical)
            continue
        marker = row['text']
        key = (marker, row['type'])
        require(key not in kinds and row['type'] in ('stored', 'ack', 'visible', 'receive'))
        kinds.add(key)
        receipt(target, samples[marker], row, commands[marker], keys, session)
        tick = row['stored_mono_ms']
        require(stored.setdefault(marker, tick) == tick)
        latest = max(latest, tick)
        for k in ('ack_mono_ms', 'visible_mono_ms'):
            if row.get(k) is not None:
                require(mono.valid_time(row[k]) and tick <= row[k])
                latest = max(latest, row[k])
    require(all((m, 'stored') in kinds for m in samples))
    if require_ack:
        require(all((m, 'ack') in kinds for m in samples))
    return session, latest, stored


def recovery(target, samples, commands, rows, keys, launch, probe):
    """Time only the stored events that were already frozen before opening chat."""
    session, latest, stored = automatic_rows(target, samples, commands, rows, keys, require_ack=False)
    require(mono.valid_time(launch) and launch <= probe['host_send_ms'] <= probe['host_receive_ms'])
    require(session == probe['mono_session'] and latest <= probe['device_ms'])
    stamps, incoming, mirrors = {}, [], []
    for marker, tick in stored.items():
        low, high = mono.interval([probe], probe['mono_session'], tick)
        require(low >= launch + 1)
        stamps[marker] = high - launch
        (incoming if samples[marker][0] != target[0] else mirrors).append(high - launch)
    require(set(stamps) == set(samples))
    require((len(incoming), len(mirrors)) in ((100, 20), (110, 110)))
    ordered = sorted(stamps.values())
    return dict(formal_case_passed=False, scope='automatic_restart_upper_bound_only',
                stored=len(stamps), first_100_last_upper_ms=ordered[99],
                first_100_within_10s=ordered[99] <= 10000,
                upper_ms=distribution(ordered), incoming_upper_ms=distribution(incoming),
                mirrors_upper_ms=distribution(mirrors))
