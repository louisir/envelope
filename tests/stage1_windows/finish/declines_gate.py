"""Reuse the fixed queue and preflight gate for the GRP-02 batch."""
import hashlib
import resume_recovery as gate
from declines import FILES

original = gate.verify_inputs


def verify_inputs():
    original()
    files = gate.lab.read(gate.OUT/'declines-inputs.json')
    gate.require(set(files)==set(FILES), 'inventory')
    for name,digest in files.items():
        gate.require(hashlib.sha256((gate.HERE/name).read_bytes()).hexdigest()==digest,name)


if __name__=='__main__':
    gate.verify_inputs = verify_inputs
    gate.PROGRAMS = {'declines':('declines.py','declines_review.py')}
    gate.main()
