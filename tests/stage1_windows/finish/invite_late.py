"""Invite a fourth account while one of the original accounts is disconnected."""
import converge
import observe_run as fixed
from guard_round import HERE, s, require, uuid
from group_round import ALL, START, C
from epochs import ACCOUNTS, SLOTS, GUESTS, ROOTS, PAIR, OTHER, POLICIES

FILES = ('invite_late.py', 'invite_late_gate.py', 'invite_late_review.py', 'epochs.py', 'converge.py', 'observe_run.py', 'observe_evidence.py')
D = 'D-W'


def late(b):
    b.next_store(GUESTS, initial=True)
    for d in GUESTS:
        b.urls[d] = b.local_url
    cases = {}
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
            cases[owner] = []
            for policy in POLICIES:
                gid = b.turn(owner, 'create', ALL, policy=policy, value=policy+owner,
                             users=[b.key_for(peer), b.key_for(C)])
                for t in (PAIR[peer], C):
                    b.turn(t, 'accept', ALL, gid=gid)
                b.compare(b.snapshot(ALL), gid, {b.key_for(t):'active' for t in START})
                cases[owner].append((policy, gid))
        require(not b.call(D, 'rows', detail=True, snapshot=True)['groups'], 'premature invitation')
    for owner, items in cases.items():
        peer = OTHER[owner]
        offline = (peer, PAIR[peer])
        online = (owner, PAIR[owner], C, D)
        waiting = {}
        with b.sessions('offline-'+owner, online):
            b.seq.update(dict.fromkeys(GUESTS, 0))
            for policy, gid in items:
                for kind in ('rename', 'avatar', 'invite'):
                    kw = dict(users=[b.key_for(D)]) if kind=='invite' else dict(value=kind+'-'+policy+owner)
                    result = b.call(owner, 'group', kind=kind, gid=gid, **kw)
                    ids = b.capture(owner, result, SLOTS if kind=='invite' else ALL)
                    waiting.update(ids)
                    b.flush(owner, ids)
            for d in online[1:]:
                b.call(d, 'pull')
            sent = b.call(owner, 'poll')['sent']
            keys = {b.active[t]['key'] for t in offline}
            require(len(waiting)==39 and all((sent[k][2]=='delivered')==(v[0] not in keys)
                    for k,v in waiting.items()), 'offline status')
            snap = b.snapshot(online)
            for policy,gid in items:
                require(snap[D]['groups'][gid]['log']==snap[owner]['groups'][gid]['log'], 'candidate history')
                b.refuse(D, 'text', gid=gid, value=uuid.uuid4().hex)
        with b.sessions('back-'+owner, SLOTS):
            b.seq.update(dict.fromkeys(GUESTS, 0))
            for d in offline:
                b.call(d, 'pull')
            b.delivered(owner, waiting)
            snap = b.snapshot(SLOTS)
            for policy, gid in items:
                for r in snap.values():
                    g = r['groups'][gid]
                    require(g['log']==snap[owner]['groups'][gid]['log'] and
                            g['name']=='rename-'+policy+owner and g['avatar']=='avatar-'+policy+owner, 'history')
                b.turn(D, 'accept', SLOTS, gid=gid)
                if policy=='consensus':
                    b.refuse(D, 'text', gid=gid, value=uuid.uuid4().hex)
                    b.turn(peer, 'endorse', SLOTS, gid=gid, value=b.key_for(D))
                b.compare(b.snapshot(SLOTS), gid, {b.key_for(d):'active' for d in ACCOUNTS})
                if policy=='verified':
                    for d in START:
                        b.local_action(D, 'trust', gid=gid, value=b.key_for(d))
                b.turn(D, 'text', SLOTS, gid=gid, value=uuid.uuid4().hex)
    b.finish(SLOTS)


if __name__=='__main__':
    original = fixed.write_new
    def record(path, data):
        if path.name=='candidate.json':
            require(data['scenario']=='reconnect_group','fixed candidate')
            data = dict(data, scenario='invite_late', extra={**data['extra'], **{
                str((HERE/name).resolve().relative_to(s.run.ROOT)): s.sha(HERE/name)
                for name in FILES}})
        original(path, data)

    fixed.write_new = record
    converge.original_scenario = late
    def observe(b):
        base = b.call
        check = b.check_sync_result
        pending_ids = {}
        def replay(d,op,r):
            sync = r.get('sync',{})
            dup = sync.get('Duplicates',0)
            if not dup or d not in pending_ids or op!='pull':
                return check(d,op,r)
            prior = pending_ids[d]
            require(0<dup<=len(prior) and not sync['Quarantined'] and not r['quarantine']
                    and prior==set(r['queued'])|(set(r['received']) & prior) and
                    sync['Imported']==len(prior-set(r['queued'])), 'deferred duplicate')
            b.log('redelivery',dict(actor=d,repeated=dup,imported=sync['Imported']))
        b.check_sync_result = replay
        def pull(d,op,**kw):
            if not (op=='pull' and b.case.startswith(('back-', 'offline-')) and d not in b.phones):
                return base(d,op,**kw)
            r = base(d,op,gap=True,**kw)
            for delay in (1,2,4):
                pending = set(r['queued'])
                if not pending:
                    break
                known = set(r['received'])
                require(not known & pending and r['quarantine']==0, 'premature receipt')
                b.log('pending_controls',dict(actor=d,count=len(pending),delay=delay))
                converge.time.sleep(delay)
                pending_ids[d] = pending
                r = base(d,op,gap=True,**kw)
                del pending_ids[d]
                require(known<=set(r['received']) and pending==set(r['queued'])|(set(r['received'])-known),
                        'windows continuity')
            require(not r['queued'] and not r['quarantine'], 'windows recovery')
            return r
        b.call = pull
        converge.run(b)
    fixed.main(observe)
