"""Owner confirmed LG attendance completed at 08:38 Beijing on Dec 30."""
import datetime as dt


def completed(lab):
    original=lab.allowed
    released=dt.datetime(2026,12,30,8,38,45,tzinfo=lab.CHINA)
    normal=dt.datetime(2026,12,30,9,15,tzinfo=lab.CHINA)
    def allowed(device,now,seconds):
        result=original(device,now,seconds)
        if result or device!='U-A' or not released<=now<normal:return result
        # Check every later protected window, including this evening.
        return original(device,normal,seconds)
    lab.allowed=allowed


def run(scenario):
    from guard_round import s, HERE, write_new, Path, sys, require
    from receipt_run import run as execute
    import rounds
    from capacity_clean import ManagedWorker
    out=Path(sys.argv[2]).resolve()
    require(not out.exists() and out.name.startswith('r30_'),'new continuation only')
    if '--vm' in sys.argv:
        for module in {s.lab,s.live.lab}:completed(module)
    rounds.Worker=ManagedWorker
    from receipt_run import __dict__ as dispatch
    def record(p,doc):
        if p.name=='candidate.json':
            for f in ['session_1230.py','capacity_clean.py','rounds.py','guard_round.py',
                      'guarded_review.py','../history/account_groups.py','../history/history.py']:
                path=(HERE/f).resolve()
                doc['extra'][str(path.relative_to(s.run.ROOT))]=s.sha(path)
        write_new(p,doc)
    dispatch['write_new']=record
    execute(scenario)

