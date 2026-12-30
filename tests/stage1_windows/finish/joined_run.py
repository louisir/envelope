"""Recheck archive, read scope, split file and legacy isolation on one candidate."""
import importlib
import sys
from pathlib import Path
import reconnect_group as fixed
from guard_round import HERE, require, s

CASES = dict(same_restore=186, readscope=56, pieces=6, legacy=18)
FILES = ('joined_run.py','joined_gate.py','joined_review.py','switchtrust.py','session_1230.py',
         'receipt_run.py','group_round.py',*(n+suffix for n in CASES for suffix in ('.py','_review.py')))


def scenario(folder):
    name, _, suffix = folder.name.rpartition('_')
    require(name in CASES and (suffix.isdigit() or suffix.startswith('host')), 'scenario')
    return name


def run():
    name = scenario(Path(sys.argv[2]))
    fn = getattr(importlib.import_module(name), name)
    write = fixed.write_new
    def record(path, data):
        if path.name == 'candidate.json':
            require(data['scenario']=='reconnect_group', 'base')
            data = dict(data,scenario=name,extra={**data['extra'], **{
                str((HERE / q).resolve().relative_to(s.run.ROOT)): s.sha(HERE / q)
                for q in FILES}})
        write(path, data)
    fixed.write_new = record
    fixed.reconnect_group = fn
    fixed.main()


if __name__=='__main__':
    run()
