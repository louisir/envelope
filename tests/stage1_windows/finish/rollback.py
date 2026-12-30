"""Inject real SQLite transaction aborts in both encrypted lab stores."""
from store_run import run
from switchtrust import setup, C, START, ALL, LABELS, OTHER, require, uuid

PHONES=('U-A','V-A')
WRITER='V-W'


def rollback(b):
    setup(b)
    require(b.vm and set(b.phones)==set(PHONES),'Android only')
    with b.sessions('populate',ALL):
        b.seq[C]=0
        gid=b.turn(WRITER,'create',ALL,policy='normal',value='original',
                   users=[b.key_for(OTHER[WRITER]),b.key_for(C)])
        b.turn('U-A','accept',ALL,gid=gid)
        b.turn(C,'accept',ALL,gid=gid)
        b.turn(WRITER,'text',ALL,gid=gid,value=uuid.uuid4().hex)
        b.exchange('U-A','text',[t for t in LABELS if t!='U-A'],
                   key=b.key_for(WRITER),texts=[uuid.uuid4().hex])
        for d in PHONES:
            for old in (11,13):
                sample=b.call(d,'migrate',old=old)['migration']
                require(sample['old']==old and sample['before']==sample['after'],'migration')
    for table in ('messages','group_events'):
        private=table=='messages'
        devices=LABELS if private else ALL
        with b.sessions('deny-'+table,devices):
            b.seq[C]=0
            marker=uuid.uuid4().hex
            if private:r=b.call(WRITER,'text',key=b.key_for(OTHER[WRITER]),texts=[marker])
            else:r=b.call(WRITER,'group',kind='rename',value=marker,gid=gid)
            ids=b.capture(WRITER,r,devices)
            b.flush(WRITER,ids)
            for d in devices:
                if d==WRITER:continue
                if d not in PHONES:
                    b.call(d,'pull')
                    continue
                r=b.call(d,'denyWrite',table=table,snapshot=True)
                require(r['before']==r['after'] and r['aborts']==1 and r['sync']['acked']==0 and
                        r['sync']['deferred_remaining']==1 and len(r['waiting'])==1 and
                        r['waiting'][0] in ids and r['waiting'][0] not in r['received'],'lost transaction '+d)
            state=b.call(WRITER,'poll')
            require(all(state['sent'][i][2]=='pending' for i,v in ids.items()
                        if v[0] in [b.active[d]['key'] for d in PHONES]),'premature receipt')
        with b.sessions('recover-'+table,devices):
            b.seq[C]=0
            for d in PHONES:
                restored=b.call(d,'state',gap=True)
                require(len(restored['queued'])==1 and restored['queued'][0] in ids,'lost deferred')
                r=b.call(d,'pull')
                require(r['sync']['imported']==1 and not r['sync']['deferred_remaining'],'recover')
            b.delivered(WRITER,ids)
            b.snapshot(devices)
    b.finish(ALL)


if __name__=='__main__':run(rollback)

