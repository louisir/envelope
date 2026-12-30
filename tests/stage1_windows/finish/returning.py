"""A returning sender must drop a departed account, on the fixed candidate."""
import reconnect_group as fixed
from guard_round import LABELS, PAIR, OTHER, ROOTS, uuid, require, HERE, s

GUESTS = ('C-W', 'D-W')
SLOTS = (*LABELS, *GUESTS)
ACCOUNTS = (*ROOTS, *GUESTS)
POLICIES = ('normal', 'verified', 'consensus')
FILES = ('returning.py', 'returning_review.py', 'returning_gate.py')


def returning(b):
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
    kept, removed = GUESTS
    for owner in ROOTS:
        peer = OTHER[owner]
        away = (peer,PAIR[peer])
        present = (owner,PAIR[owner],*GUESTS)
        active = tuple(t for t in SLOTS if t!=removed)
        groups = []
        with b.sessions('start-'+owner,SLOTS):
            b.seq.update(dict.fromkeys(GUESTS,0))
            for policy in POLICIES:
                gid = b.turn(owner,'create',SLOTS,policy=policy,value=policy+owner,
                             users=[b.key_for(t) for t in (peer,*GUESTS)])
                for d in (PAIR[peer],*GUESTS):
                    b.turn(d,'accept',SLOTS,gid=gid)
                if policy=='verified':
                    for d in (owner,kept,removed):
                        b.local_action(peer,'trust',gid=gid,value=b.key_for(d))
                b.compare(b.snapshot(SLOTS),gid,{b.key_for(t):'active' for t in ACCOUNTS})
                groups.append(gid)
        waiting = {}
        with b.sessions('away-'+owner,present):
            b.seq.update(dict.fromkeys(GUESTS,0))
            for gid in groups:
                r = b.call(owner,'group',kind='remove',gid=gid,value=b.key_for(removed))
                fresh = b.capture(owner,r,SLOTS)
                waiting.update(fresh)
                b.flush(owner,fresh)
                for d in present[1:]:
                    b.call(d,'pull')
            sent = b.call(owner,'poll')['sent']
            absent = {b.active[d]['key'] for d in away}
            require(len(waiting)==15 and all((sent[k][2]=='delivered')==(v[0] not in absent)
                    for k,v in waiting.items()),'offline')
        with b.sessions('return-'+owner,SLOTS):
            b.seq.update(dict.fromkeys(GUESTS,0))
            old = b.snapshot(away)
            for d in away:
                require(all(old[d]['groups'][gid]['members'][b.key_for(removed)]=='active'
                        for gid in groups),'stale state missing')
                b.call(d,'pull')
            b.delivered(owner,waiting)
            current = b.snapshot(SLOTS)
            for gid in groups:
                b.compare(current,gid,{b.key_for(t):'removed' if t==removed else 'active' for t in ACCOUNTS})
                for kind in ('text','file'):
                    b.turn(peer,kind,active,gid=gid,value=uuid.uuid4().hex)
                for kind in ('sealtext','seal'):
                    wire = b.local_action(peer,kind,gid=gid,value=uuid.uuid4().hex)['wire']
                    b.check_import(removed,'open',wire,'rejected')
                    b.check_import(kept,'open',wire,'ok')
    b.finish(SLOTS)


if __name__ == '__main__':
    original = fixed.write_new
    def record(path, data):
        if path.name == 'candidate.json':
            require(data['scenario'] == 'reconnect_group', 'fixed candidate')
            data = dict(data, scenario='returning', extra={**data['extra'], **{
                str((HERE / name).resolve().relative_to(s.run.ROOT)): s.sha(HERE / name)
                for name in FILES}})
        original(path, data)

    fixed.write_new = record
    fixed.reconnect_group = returning
    fixed.main()
