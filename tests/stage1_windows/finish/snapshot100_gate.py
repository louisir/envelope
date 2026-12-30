"""Reuse the fixed queue and preflight gate for the MD-11 batch."""
import hashlib
import resume_recovery as gate
from snapshot100 import FILES

original = gate.verify_inputs


def verify_inputs():
    original()
    files = gate.lab.read(gate.OUT/'snapshot100-inputs.json')
    gate.require(set(files)==set(FILES), 'inventory')
    for name,digest in files.items():
        gate.require(hashlib.sha256((gate.HERE/name).read_bytes()).hexdigest()==digest,name)


if __name__=='__main__':
    gate.verify_inputs = verify_inputs
    gate.PROGRAMS = {'snapshot100':('snapshot100.py','snapshot100_review.py')}
    gate.main()
