"""Reuse the original queue, guards, retirement and release checks."""
import hashlib
import resume_recovery as gate

original = gate.verify_inputs


def verify_inputs():
    original()
    files = gate.lab.read(gate.OUT / 'epochs-inputs.json')
    gate.require(set(files) == {'epochs.py','epochs_gate.py','epochs_review.py'}, 'extension inventory')
    for name, digest in files.items():
        gate.require(hashlib.sha256((gate.HERE/name).read_bytes()).hexdigest() == digest, name)


if __name__ == '__main__':
    gate.verify_inputs = verify_inputs
    gate.PROGRAMS = {'epochs': ('epochs.py', 'epochs_review.py')}
    gate.main()
