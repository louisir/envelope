"""Generate a single-device sample using the product API. Never serialize a private identity."""
import base64
import ctypes
import hashlib
import json
from receipt_run import run
from guard_round import require, ROOTS, LABELS, PAIR, OTHER, uuid


def sample(lib,contacts):
    ffi=ctypes.CDLL(str(lib))
    release=ffi.envelope_ffi_free_string
    release.argtypes=[ctypes.c_void_p]
    release.restype=None
    def invoke(name,*args):
        f=getattr(ffi,'envelope_ffi_'+name)
        f.argtypes=[ctypes.c_uint64 if isinstance(a,int) else ctypes.c_char_p for a in args]
        f.restype=ctypes.c_void_p
        ptr=f(*[a.encode() if isinstance(a,str) else a for a in args])
        require(ptr,'native result')
        try:doc=json.loads(ctypes.string_at(ptr))
        finally:release(ptr)
        require(doc.get('ok') is True,'native '+name)
        return doc['value']
    def account():
        return invoke('recover_identity','test',invoke('generate_recovery_phrase'))
    sender,receiver=account(),account()
    def seal(contact,n):
        return invoke('encrypt_opaque_text',sender['identity_json'],contact,uuid.uuid4().hex,n)
    def wire(msg):
        data=base64.urlsafe_b64decode(msg['envelope_b64']+'===')
        require(len(data)==msg['envelope_len'],'size')
        return base64.b64encode(data).decode()
    valid=seal(receiver['contact_json'],1)
    proof=invoke('decrypt_opaque_text',receiver['identity_json'],sender['contact_json'],valid['envelope_b64'])
    require(proof['text']==valid['text'] and proof['envelope_id']==valid['envelope_id'],'legacy roundtrip')
    msgs={d:seal(json.dumps(contacts[d]),n) for n,d in enumerate(ROOTS,2)}
    require(all(m['recipient_key_id']==contacts[d]['key_id'] for d,m in msgs.items()),'target account')
    return dict(control=wire(valid),**{d:wire(m) for d,m in msgs.items()})


def legacy(b):
    b.start()
    samples=sample(b.local/'envelope_ffi.dll',b.contacts)
    b.log('legacy_sample',dict(loopback=True,hashes={k:hashlib.sha256(base64.b64decode(v)).hexdigest()
                                                       for k,v in samples.items()}))
    with b.sessions('prior'):
        for d in ROOTS:b.talk(d)
    with b.sessions('legacy'):
        for d in LABELS:
            base=b.call(d,'rows',snapshot=True,detail=True)
            owner=d if d in ROOTS else PAIR[d]
            for name in ['control',owner]:
                r=b.check_import(d,'open',samples[name],'rejected',snapshot=True,detail=True)
                require(all(r[k]==base[k] for k in ('rows','sent','received','contacts','groups','roster')),
                        'side effects')
    with b.sessions('current'):
        for d in ROOTS:
            peer=OTHER[d]
            wire=b.call(d,'sealtext',key=b.key_for(peer),seed=uuid.uuid4().hex,size=8)['wire']
            for t in (peer,PAIR[peer]):
                b.check_import(t,'open',wire,'ok')
                b.check_import(t,'open',wire,'rejected')
        for d in LABELS:
            b.exchange(d,'text',[t for t in LABELS if t!=d],key=b.key_for(OTHER[d]),texts=[uuid.uuid4().hex])
    b.finish()


if __name__=='__main__':run(legacy)
