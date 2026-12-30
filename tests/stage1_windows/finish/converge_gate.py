"""Reuse the fixed queue and preflight gate for the group recovery batch."""
import hashlib
import resume_recovery as gate
from converge import FILES

original = gate.verify_inputs


def verify_inputs():
    original()
    files = gate.lab.read(gate.OUT/'converge2-inputs.json')
    gate.require(set(files)==set(FILES), 'inventory')
    for name,digest in files.items():
        gate.require(hashlib.sha256((gate.HERE/name).read_bytes()).hexdigest()==digest,name)


if __name__=='__main__':
    gate.verify_inputs = verify_inputs
    gate.PROGRAMS = {'groups':('converge.py','converge_review.py')}
    gate.main()
