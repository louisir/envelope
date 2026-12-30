"""One ticket per scenario, using the fixed private candidate."""
import hashlib
import resume_recovery as gate
from joined_run import CASES, FILES

original = gate.verify_inputs


def verify_inputs():
    original()
    files = gate.lab.read(gate.OUT/'joined-inputs.json')
    gate.require(set(files)==set(FILES), 'joined input inventory')
    for name, digest in files.items():
        gate.require(hashlib.sha256((gate.HERE/name).read_bytes()).hexdigest()==digest, name)


if __name__=='__main__':
    gate.verify_inputs = verify_inputs
    gate.PROGRAMS = {key:('joined_run.py','joined_review.py') for key in CASES}
    gate.main()
