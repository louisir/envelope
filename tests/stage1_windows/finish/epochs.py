"""Offline packages issued before and after group removal, on the fixed candidate."""
import reconnect_group as fixed
from guard_round import LABELS, PAIR, OTHER, ROOTS, uuid, require, HERE, s

GUESTS = ('C-W', 'D-W')
SLOTS = (*LABELS, *GUESTS)
ACCOUNTS = (*ROOTS, *GUESTS)
POLICIES = ('normal', 'verified', 'consensus')
FILES = ('epochs.py', 'epochs_review.py', 'epochs_gate.py')


def epochs(b):
    b.next_store(GUESTS, initial=True)
    for d in GUESTS:
        b.urls[d] = b.local_url
    with b.sessions('enroll', SLOTS):
        b.seq.update(dict.fromkeys(GUESTS, 0))
        for d in ACCOUNTS:
            r = b.call(d, 'root', detail=True, history=True)
            b.enroll(d, r)
            b.contacts[d] = r['roster']['root_contact']
        for d in ACCOUNTS:
            for t in ACCOUNTS:
                if d != t:
                    b.call(d, 'add', contact=b.contacts[t], remark='member-'+t)
        for d in ROOTS:
            b.link(d, 2)
    for owner in ROOTS:
        peer = OTHER[owner]
        excluded = (peer, PAIR[peer])
        remaining = (owner, PAIR[owner], *GUESTS)
        for policy in POLICIES:
            case = policy + '-' + owner
            members = {b.key_for(t): 'active' for t in ACCOUNTS}
            old = []
            with b.sessions('before-' + case, SLOTS):
                b.seq.update(dict.fromkeys(GUESTS, 0))
                gid = b.turn(owner, 'create', SLOTS, policy=policy, value=case,
                             users=[b.key_for(t) for t in (peer, *GUESTS)])
                for kind in ('text', 'file'):
                    b.refuse(peer, kind, gid=gid, value=uuid.uuid4().hex)
                for t in (PAIR[peer], *GUESTS):
                    b.turn(t, 'accept', SLOTS, gid=gid)
                b.compare(b.snapshot(SLOTS), gid, members)
                if policy == 'verified':
                    for t in (peer, *GUESTS):
                        b.local_action(owner, 'trust', gid=gid, value=b.key_for(t))
                for kind in ('text', 'file'):
                    b.turn(owner, kind, SLOTS, gid=gid, value=uuid.uuid4().hex)
                for kind in ('sealtext', 'seal'):
                    wire = b.local_action(owner, kind, gid=gid, value=uuid.uuid4().hex)['wire']
                    b.check_import(GUESTS[0], 'open', wire, 'ok')
                    old.append(wire)
                b.turn(owner, 'remove', SLOTS, gid=gid, value=b.key_for(peer))
                members[b.key_for(peer)] = 'removed'
                b.compare(b.snapshot(SLOTS), gid, members)
            with b.sessions('after-' + case, SLOTS):
                b.seq.update(dict.fromkeys(GUESTS, 0))
                b.compare(b.snapshot(SLOTS), gid, members)
                for wire in old:
                    for t in (*excluded, *GUESTS):
                        b.check_import(t, 'open', wire, 'rejected')
                for t in excluded:
                    b.refuse(t, 'text', gid=gid, value=uuid.uuid4().hex)
                for kind in ('text', 'file'):
                    b.turn(owner, kind, remaining, gid=gid, value=uuid.uuid4().hex)
                for kind in ('sealtext', 'seal'):
                    wire = b.local_action(owner, kind, gid=gid, value=uuid.uuid4().hex)['wire']
                    for t in excluded:
                        b.check_import(t, 'open', wire, 'rejected')
                    for t in GUESTS:
                        b.check_import(t, 'open', wire, 'ok')
                        b.check_import(t, 'open', wire, 'rejected')
    b.finish(SLOTS)


if __name__ == '__main__':
    original = fixed.write_new
    def record(path, data):
        if path.name == 'candidate.json':
            require(data['scenario'] == 'reconnect_group', 'fixed candidate')
            data = dict(data, scenario='epochs', extra={**data['extra'], **{
                str((HERE / name).resolve().relative_to(s.run.ROOT)): s.sha(HERE / name)
                for name in FILES}})
        original(path, data)

    fixed.write_new = record
    fixed.reconnect_group = epochs
    fixed.main()
