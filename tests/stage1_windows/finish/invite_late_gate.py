"""Reuse the fixed queue and preflight gate for the GRP-08 batch."""
import hashlib
import resume_recovery as gate
from invite_late import FILES

original = gate.verify_inputs
parent = gate.OUT
work = gate.WORK
gate.OUT = parent/'observe2'
gate.WORK = work.parent/'Envelope-D7-301721'


def verify_inputs():
    gate.OUT, gate.WORK = parent, work
    try:
        original()
    finally:
        gate.OUT, gate.WORK = parent/'observe2', work.parent/'Envelope-D7-301721'
    sha = lambda path:hashlib.sha256(path.read_bytes()).hexdigest()
    gate.require(sha(gate.OUT/'freeze.json')=='5722439ceb444ba382c5b806e666e379d625a590d3d11dfa84664bd450b48da4' and
                 sha(gate.OUT/'observer.json')=='37615ac846b9fdccb5094d8293f69bd084fc99cb594465d210d2e3a2387c2f53','observer')
    frozen = gate.lab.read(gate.OUT/'freeze.json')
    for name,digest in frozen['files'].items():
        gate.require(sha(gate.WORK/'win/worker'/name)==digest,name)
    gate.require(sha(gate.WORK/'phone/build/app/outputs/flutter-apk/app-profile.apk')==frozen['apk'],'apk')
    files = gate.lab.read(gate.OUT/'invite_late-inputs.json')
    gate.require(set(files)==set(FILES), 'inventory')
    for name,digest in files.items():
        gate.require(hashlib.sha256((gate.HERE/name).read_bytes()).hexdigest()==digest,name)


if __name__=='__main__':
    gate.verify_inputs = verify_inputs
    gate.PROGRAMS = {'invite_late':('invite_late.py','invite_late_review.py')}
    gate.main()
