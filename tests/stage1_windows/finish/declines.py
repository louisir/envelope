"""No business content for a pending or declined invitation, on the fixed candidate."""
import reconnect_group as fixed
from guard_round import LABELS, PAIR, OTHER, ROOTS, uuid, require, HERE, s

GUESTS = ('C-W', 'D-W')
SLOTS = (*LABELS, *GUESTS)
ACCOUNTS = (*ROOTS, *GUESTS)
POLICIES = ('normal', 'verified', 'consensus')
FILES = ('declines.py', 'declines_review.py', 'declines_gate.py')


def declines(b):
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
        outsiders = (peer,PAIR[peer])
        members = (owner,PAIR[owner],*GUESTS)
        for policy in POLICIES:
            with b.sessions(policy+'-'+owner,SLOTS):
                b.seq.update(dict.fromkeys(GUESTS,0))
                gid = b.turn(owner,'create',SLOTS,policy=policy,value=policy+owner,
                             users=[b.key_for(t) for t in (peer,*GUESTS)])
                for d in GUESTS:
                    b.turn(d,'accept',SLOTS,gid=gid)
                if policy=='verified':
                    for d in GUESTS:
                        b.local_action(owner,'trust',gid=gid,value=b.key_for(d))
                for status in ('pending','left'):
                    if status=='left':
                        b.turn(PAIR[peer],'leave',SLOTS,gid=gid)
                    expected = {b.key_for(t):status if t==peer else 'active' for t in ACCOUNTS}
                    b.compare(b.snapshot(SLOTS),gid,expected)
                    for d in outsiders:
                        for kind in ('text','file'):
                            b.refuse(d,kind,gid=gid,value=uuid.uuid4().hex)
                    for kind in ('text','file'):
                        b.turn(owner,kind,members,gid=gid,value=uuid.uuid4().hex)
                    for kind in ('sealtext','seal'):
                        wire = b.local_action(owner,kind,gid=gid,value=uuid.uuid4().hex)['wire']
                        for d in outsiders:
                            b.check_import(d,'open',wire,'rejected')
                        for d in GUESTS:
                            b.check_import(d,'open',wire,'ok')
    b.finish(SLOTS)


if __name__ == '__main__':
    original = fixed.write_new
    def record(path, data):
        if path.name == 'candidate.json':
            require(data['scenario'] == 'reconnect_group', 'fixed candidate')
            data = dict(data, scenario='declines', extra={**data['extra'], **{
                str((HERE / name).resolve().relative_to(s.run.ROOT)): s.sha(HERE / name)
                for name in FILES}})
        original(path, data)

    fixed.write_new = record
    fixed.reconnect_group = declines
    fixed.main()
