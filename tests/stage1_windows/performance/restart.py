"""Fresh client processes, no new send. Keep the original acceptance driver checks."""
from pathlib import Path
import argparse
import sys
from types import SimpleNamespace

repo=Path(__file__).resolve().parents[3]
cli=argparse.ArgumentParser()
cli.add_argument('run',choices=['live13','live14','live15','live16'])
cli.add_argument('apk',type=Path)
cli.add_argument('sha')
cli.add_argument('tag',choices=['REOPEN13','REOPEN14','RECHECK13','RECHECK14','REOPEN15','REOPEN16','RECHECK15','RECHECK16'])
params=cli.parse_args()
sys.path.insert(0,str(repo/('.local-secrets/perf-'+params.run)/'scripts'))
import acceptance_live as live
live.APP=live.LAB_PACKAGES[params.run]
live.ACTIVITY=live.APP+'/com.iamlouis.envelope.MainActivity'
root=live.BASE/params.run
path=root/('batch-'+params.tag)
original=live.worker
original_events=live.events


def observe(profile,where,vm,d,op,*args,**kwargs):
    reply=original(profile,where,vm,d,op,*args,**kwargs)
    if d in live.PHONES and op=='load':
        fields=('active','chat_rows','chat_open','tls','ok','device_key_id','peer_key_id','account_key_id')
        if params.run in ('live14','live16'):
            fields+=('local_total',)
        live.write_new(path/(d+'-loaded.json'),{k:reply[k] for k in fields})
    return reply


def inventory(profile,where,vm,devices):
    result=original_events(profile,where,vm,devices)
    if devices==live.PHONES:
        for d in ('U-W','V-W'):
            live.write_new(path/(d+'-inspect.json'),original(profile,where,vm,d,'inspect'))
    return result


if __name__=='__main__':
    args=SimpleNamespace(run_id=params.run,tag=params.tag,apk=params.apk,sha256=params.sha,count=1,
        four=True,windows=False,inspect=False,prepare=False,probe_clocks=True,extra_vm=False,
        recover_from=None,resume_partial=None,compare_to=None,monotonic=False,phases=True,vault=False)
    live.events=inventory
    live.worker=observe
    binary=live.BASE/('windows-live-'+{'live14':'v32','live16':'v33'}.get(params.run,'v31'))
    sys.exit(live.run(args,live.read(live.lab.PROFILE),root,binary))
