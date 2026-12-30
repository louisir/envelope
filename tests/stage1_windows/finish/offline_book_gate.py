"""Reuse the fixed queue and preflight gate for the MD-12 batch."""
import hashlib
import resume_recovery as gate
from offline_book import FILES

original = gate.verify_inputs


def verify_inputs():
    original()
    files = gate.lab.read(gate.OUT/'offline_book-inputs.json')
    gate.require(set(files)==set(FILES), 'inventory')
    for name,digest in files.items():
        gate.require(hashlib.sha256((gate.HERE/name).read_bytes()).hexdigest()==digest,name)


if __name__=='__main__':
    gate.verify_inputs = verify_inputs
    gate.PROGRAMS = {'offline_book':('offline_book.py','offline_book_review.py')}
    gate.main()
