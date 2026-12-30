"""MD-11. A hundred visible contacts and a removed entry, no pre-link history transfer."""
import ctypes
import json
import reconnect_group as fixed
from guard_round import LABELS, ROOTS, PAIR, OTHER, uuid, require, HERE, s

FILES = ('snapshot100.py','snapshot100_review.py','snapshot100_gate.py')


def public_contacts(library):
    ffi = ctypes.CDLL(str(library))
    release = ffi.envelope_ffi_free_string
    release.argtypes = [ctypes.c_void_p]
    release.restype = None

    def native(op, *values):
        call = getattr(ffi, 'envelope_ffi_' + op)
        call.argtypes = [ctypes.c_char_p] * len(values)
        call.restype = ctypes.c_void_p
        ptr = call(*(v.encode() for v in values))
        require(ptr, 'fixture')
        try:
            result = json.loads(ctypes.string_at(ptr))
        finally:
            release(ptr)
        require(result['ok'], 'fixture operation')
        return result['value']

    for i in range(100):
        card = native('recover_identity', 'Fixture-'+str(i), native('generate_recovery_phrase'))
        yield json.loads(card['contact_json'])


def snapshot100(b):
    cards = list(public_contacts(b.local/'envelope_ffi.dll'))
    require(len({card['key_id'] for card in cards}) == 100, 'contact set')
    expected = {}
    with b.sessions('originals', ROOTS):
        for actor in ROOTS:
            reply = b.call(actor, 'root', history=True, detail=True)
            b.enroll(actor, reply)
            b.contacts[actor] = reply['roster']['root_contact']
        for actor in ROOTS:
            peer = b.contacts[OTHER[actor]]
            b.call(actor, 'add', contact=peer, remark='peer-'+actor)
            expected[actor] = {peer['key_id']: 'peer-'+actor}
    for actor in ROOTS:
        for start in range(0, 100, 25):
            with b.sessions('contacts-'+actor+'-'+str(start), [actor]):
                for i in range(start, start+25):
                    remark = '备注-'+actor+'-'+str(i)
                    key = cards[i]['key_id']
                    result = b.call(actor, 'add', contact=cards[i], remark=remark)
                    expected[actor][key] = remark
                    require(result['contacts']==expected[actor], 'contact insert')
                if start == 75:
                    result = b.call(actor, 'delete', key=key)
                    del expected[actor][key]
                    require(result['contacts']==expected[actor] and len(expected[actor])==100,'deletion')
    with b.sessions('before-link', ROOTS):
        for d in ROOTS:
            peer = OTHER[d]
            b.exchange(d,'text',[peer],key=b.key_for(peer),texts=[uuid.uuid4().hex])
            b.exchange(d,'file',[peer],key=b.key_for(peer),size=8192,seed=uuid.uuid4().hex)
    with b.sessions('binding'):
        call = b.call
        def measure(d, op, **kw):
            r = call(d,op,**kw)
            if op=='approve':
                data = json.dumps(r['approval'],separators=(',',':'),ensure_ascii=False).encode()
                b.log('package_measurement',dict(actor=d,utf8=len(data),encrypted=bool(r['approval']['contacts_envelope_b64'])))
            return r
        b.call = measure
        try:
            for d in ROOTS:
                b.link(d,2)
        finally:
            b.call = call
    with b.sessions('restart'):
        before = b.snapshot(LABELS)
        for d in ROOTS:
            for t in (d,PAIR[d]):
                require(before[t]['contacts']==expected[d] and len(before[t]['rows'])==(4 if d==t else 0),'history')
        for d in LABELS:
            b.exchange(d,'text',[t for t in LABELS if t!=d],key=b.key_for(OTHER[d]),texts=[uuid.uuid4().hex])
    b.finish()


if __name__=='__main__':
    original = fixed.write_new
    def record(path, data):
        if path.name=='candidate.json':
            require(data['scenario']=='reconnect_group','base')
            data = dict(data,scenario='snapshot100',extra={**data['extra'], **{
                str((HERE/n).resolve().relative_to(s.run.ROOT)): s.sha(HERE/n) for n in FILES}})
        original(path,data)
    fixed.write_new = record
    fixed.reconnect_group = snapshot100
    fixed.main()
