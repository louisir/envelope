"""Export only fixed numeric Windows inspect aggregates from an offline batch."""
import argparse
import hashlib
from pathlib import Path
import re

if __package__:
    from .acceptance_evidence import loads, write_new
    from .acceptance_live_stalls import local, require, source
else:
    from acceptance_evidence import loads, write_new
    from acceptance_live_stalls import local, require, source


WINDOWS = ('U-W', 'V-W')
ASSEMBLY = 'Envelope.Windows.Acceptance.dll'
CONTAINERS = {
    'messages': ('message_ciphertext', 'message_verified_results'),
    'pending_envelopes': ('pending_ciphertext', 'pending_contact', 'pending_commit_receipt',
                          'pending_recipient_result', 'pending_expiry_receipt'),
    'recipient_result_outbox': ('outbox_signed_result',),
    'applied_events': (),
}
OVERLAPS = {'pending_ciphertext_in_messages': 'pending_ciphertext',
            'pending_repeated_contact': 'pending_contact'}
STRINGS = tuple(field for fields in CONTAINERS.values() for field in fields)
FIELDS = ('profile_version', 'nested_in_parent', 'plaintext_bytes', 'profiled_bytes') + tuple(
    key + suffix for key in (*CONTAINERS, *STRINGS, *OVERLAPS) for suffix in ('_count', '_bytes'))


def number(value):
    return type(value) is int and 0 <= value <= 2**31-1


def profile(data):
    """The four containers are additive. String totals and overlaps are not."""
    require(isinstance(data, dict) and set(data) == set(FIELDS) and all(number(v) for v in data.values()))
    require(data['profile_version'] == data['nested_in_parent'] == 1)

    def count(key):
        return data[key+'_count']

    def size(key):
        return data[key+'_bytes']

    require(sum(map(size, CONTAINERS)) == data['profiled_bytes'] < data['plaintext_bytes'])
    for key in (*STRINGS, *OVERLAPS):
        # Only nonempty JSON string tokens, including their two quotes.
        require((count(key) == 0) == (size(key) == 0) and size(key) >= 3 * count(key))
    for container, children in CONTAINERS.items():
        n = count(container)
        if n == 0:
            # A missing account has no applied-events object at all.
            require(size(container) == 2 or (container == 'applied_events' and size(container) == 0))
        else:
            # Even empty row objects have braces, separators and an outer array.
            require(size(container) >= 3*n + 1 + sum(map(size, children)))
        require(all(count(child) <= n for child in children))
    for subset, parent in OVERLAPS.items():
        remaining = count(parent) - count(subset)
        rest_bytes = size(parent) - size(subset)
        require(remaining >= 0 and rest_bytes >= 3*remaining and (remaining or rest_bytes == 0))
    require(count('pending_repeated_contact') < count('pending_contact') or count('pending_contact') == 0)
    require(count('pending_ciphertext_in_messages') <= count('message_ciphertext') and
            size('pending_ciphertext_in_messages') <= size('message_ciphertext'))
    return {key: data[key] for key in FIELDS}


def inspection(data):
    require(isinstance(data, dict) and data.get('ok') is True)
    messages = data.get('messages')
    require(isinstance(messages, list) and number(data.get('message_count'))
            and data['message_count'] == len(messages))
    for key, field in (('duplicate_envelopes', 'envelope_id'), ('duplicate_logical_messages', 'logical_message_id')):
        require(number(data.get(key)) and data[key] == 0)
        require(all(isinstance(row, dict) and isinstance(row.get(field), str) and row[field] for row in messages))
        require(len({row[field] for row in messages}) == len(messages))
    stats = profile(data.get('size_profile'))
    # The profile includes hidden rows. The inspect list counts visible lab messages only.
    require(stats['messages_count'] >= len(messages))
    return dict(message_count=len(messages), duplicate_envelopes=0, duplicate_logical_messages=0,
                size_profile=stats)


def analyze(batch):
    batch = local(Path(batch))
    inputs = {}

    def read(name):
        path = source(batch, name)
        require(path == batch/name)
        raw = path.read_bytes()
        inputs[name] = hashlib.sha256(raw).hexdigest()
        try:
            return loads(raw)
        except ValueError:
            # Duplicate member errors may include a private property name.
            raise ValueError('invalid size evidence') from None

    plan = read('plan.json')
    require(isinstance(plan, dict) and isinstance(plan.get('build'), str)
            and re.fullmatch(r'windows-live-v[1-9][0-9]*', plan['build']))
    hashes = plan.get('hashes')
    require(isinstance(hashes, dict) and isinstance(hashes.get(ASSEMBLY), str)
            and re.fullmatch(r'[0-9a-fA-F]{64}', hashes[ASSEMBLY]))
    devices = {role: inspection(read(role+'-inspect.json')) for role in WINDOWS}
    require(devices['U-W']['message_count'] == devices['V-W']['message_count'])
    return dict(formal_case_passed=False, build=plan['build'], acceptance_sha256=hashes[ASSEMBLY].lower(),
                input_sha256=inputs, devices=devices)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--batch', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    try:
        require(not local(args.out).is_relative_to(local(args.batch)))
        write_new(args.out, analyze(args.batch))
    except (ValueError, TypeError, KeyError, OSError, RecursionError):
        raise SystemExit('Invalid size evidence or output path') from None
