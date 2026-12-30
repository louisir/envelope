"""Authenticated test files with an invalid part hash or invalid total hash."""
import os
import shutil
import time
from group_round import START, C, ALL
from guard_round import LABELS, ROOTS, OTHER, uuid, Path, require, HERE, s, write_new
from receipt_run import run as run_receipts

U='U-A'
PAIR=(U,'U-W')


def badfiles(b):
    # A disposable extra local sender uses its own copy of the application
    # core. All four network endpoints keep exactly the frozen client files.
    source=b.local.parent/'checksum-bin/Envelope.Windows.Core.dll'
    folder=b.local.parent/('checksum-sender-'+uuid.uuid4().hex)
    folder.mkdir()
    for filename in s.run.FILES:
        shutil.copyfile(source if filename==source.name else b.local/filename,folder/filename)
    files={filename:s.sha(folder/filename) for filename in s.run.FILES}
    require({k for k,v in files.items() if s.sha(b.local/k)!=v}=={source.name},'sender isolation')
    memo=dict(files=files,fixture=s.sha(HERE/'badfiles_prepare.py'),
              input=s.sha(b.local.parent/'checksum-core/Application/EnvelopeClientEngine.DeviceFiles.cs'))
    if b.vm:require(memo==s.lab.read(b.out.parent/'checksum-freeze.json'),'test sender')
    write_new(b.out/'sender.json',memo)
    launch=b.launch
    def spawn(d,label,/,**cfg):
        old=b.local
        try:
            if d==C:
                require(cfg['url'].startswith('http://127.0.0.1:'),'loopback sender')
                b.local=folder
            return launch(d,label,**cfg)
        finally:b.local=old
    b.launch=spawn
    b.next_store([C],initial=True)
    b.urls[C]=b.local_url
    with b.sessions('enroll',ALL):
        b.seq[C]=0
        for d in START:
            r=b.call(d,'root',detail=True,history=True)
            b.enroll(d,r)
            b.contacts[d]=r['roster']['root_contact']
        for d,t in [(C,U),(U,C),(U,'V-W'),('V-W',U)]:
            b.call(d,'add',contact=b.contacts[t],remark='member-'+t)
        for d in ROOTS:b.link(d,2)
    with b.sessions('queue',ALL):
        b.seq[C]=0
        for size in (8193,8194,8195):
            r=b.call(C,'file',key=b.key_for(U),seed=uuid.uuid4().hex,size=size)
            ids=b.capture(C,r,PAIR)
            require(all(v[1]=='replicated' for v in ids.values()),'submit')
    check=b.check_sync_result
    def mixed(d,op,r):
        if op!='pull' or d not in PAIR:return check(d,op,r)
        x=r['sync']
        require(x.get('Quarantined',x.get('quarantined'))==2 and
                x.get('Imported',x.get('imported'))==1 and not x.get('deferred_remaining'),'rejections')
    with b.sessions('receive',ALL):
        b.seq[C]=0
        b.check_sync_result=mixed
        for d in PAIR:
            b.call(d,'pull')
            row,=b.call(d,'rows')['rows']
            require(row['size']==8195,'visible file')
        b.check_sync_result=check
        for _ in range(5):
            r=b.call(C,'poll')
            if all(r['sent'][i][2]==('rejected' if n<4 else 'delivered') for n,i in enumerate(b.ids)):break
            time.sleep(1)
        else:raise RuntimeError('terminal results')
        for d in LABELS:
            b.exchange(d,'text',[t for t in LABELS if t!=d],key=b.key_for(OTHER[d]),texts=[uuid.uuid4().hex])
        for d in PAIR:
            b.exchange(d,'text',[C,*[t for t in PAIR if t!=d]],key=b.key_for(C),texts=[uuid.uuid4().hex])
    b.finish(ALL)


if __name__=='__main__':
    # Reuse the audit that requires exactly four signed refusals out of 22.
    serve=s.run.serve
    def serve_mixed(*args,**kwargs):
        os.environ['ENVELOPE_UNKNOWN_FIRST_FOUR']='1'
        try:return serve(*args,**kwargs)
        finally:os.environ.pop('ENVELOPE_UNKNOWN_FIRST_FOUR',None)
    s.run.serve=serve_mixed
    run_receipts(badfiles)
