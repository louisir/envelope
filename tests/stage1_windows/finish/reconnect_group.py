"""Run a frozen private candidate under the shared D7 device guards."""
import os
import rounds
from capacity_clean import ManagedWorker
from guard_round import Batch, HERE, Path, sys, s, write_new, require


def main():
    work=Path(sys.argv[1]).resolve(strict=True)
    out=Path(sys.argv[2]).resolve()
    base=s.run.ROOT/'artifacts/acceptance/Continue-20261230-0838'
    parent=base.parent/'Recovery-20261230-1657'
    old=s.lab.read(parent/'freeze.json')
    candidate=work/'candidate'
    manifest=s.lab.read(parent/'retry/inputs.json')
    files,previous,etcd=s.bundle(work,release_relay=True)
    relay,=(work/'cap').glob('ha_runtime-*.exe')
    require(out.parent==parent/'retry' and not out.exists() and
            files==manifest['files'] and s.sha(relay)==old['relay'] and
            s.sha(previous)==s.lab.read(base/'v10/freeze.json')['relay'] and
            s.sha(etcd)==old['etcd'],'bundle')
    require('--probe' not in sys.argv and '--previous' not in sys.argv,'reuse verified installation only')
    for path,original in old['source'].items():
        digest=manifest['patch'].get(Path(path).as_posix(),original)
        require(s.sha(s.run.ROOT/path)==digest,'source '+path)
        if Path(path).as_posix() in manifest['patch']:
            require(s.sha(candidate/path)==digest,'build source')
    require(s.sha(work/'phone/build/app/outputs/flutter-apk/app-profile.apk')==manifest['apk'],'apk')
    def record(p,data):
        if p.name=='candidate.json':
            generated={q.name:s.sha(q) for q in [
                work/'guard-runner/History.cs',work/'guard-runner/Sync.cs',
                *(work/'phone/lib'/n for n in ['history.dart','sync.dart','android_db_store.dart','main.dart',
                    'android_secure_store.dart','android_relay_ha_client.dart','net01.dart'])]}
            prior=s.lab.read(parent/'retry/preflight2/candidate.json')['generated']
            require(generated==prior,'instrumentation')
            if data['vm']:
                require(data['frozen']['apk']!=old['apk'],'mobile change')
                profile=s.lab.read(s.lab.PROFILE)
                data['platforms']={}
                for label in s.live.PHONES:
                    info=s.live.guard_phone(profile,label,180)
                    data['platforms'][label]={k:info[k] for k in ('manufacturer','model','android','api')}
            extra=[HERE/q for q in ('reconnect_group.py','reconnect_group_review.py','review.py','group_round.py','../history/account_groups.py','guarded_review.py',
                'rounds.py','guard_round.py','capacity_clean.py','capacity_pages.py','../sync/check/verify.py')]
            data=dict(data,scenario='reconnect_group',generated=generated,extra={
                str(q.resolve().relative_to(s.run.ROOT)):s.sha(q) for q in extra})
        write_new(p,data)
    s.bundle=lambda *args,**kwargs:(files,relay,etcd)
    s.write_new=record
    rounds.Worker=ManagedWorker
    os.environ.pop('ENVELOPE_UNKNOWN_FIRST_FOUR',None)
    os.environ['ENVELOPE_D4_BACKLOG']='120'
    class Run(Batch):
        def scenario(self):
            reconnect_group(self)
    s.main(Run,[s.run.ROOT/k for k in old['source']]+[HERE/'resilience_fixed.py',
        HERE/'resilience.py',HERE/'resilience_review.py'],security=True)





from guard_round import LABELS, ROOTS, PAIR, OTHER, uuid
from group_round import ALL, START, C


def reconnect_group(b):
    b.next_store([C],initial=True)
    b.urls[C]=b.local_url
    expected={}
    cases={}
    with b.sessions('enroll',ALL):
        b.seq[C]=0
        for d in START:
            r=b.call(d,'root',detail=True,history=True)
            b.enroll(d,r)
            b.contacts[d]=r['roster']['root_contact']
            expected[b.key_for(d)]='active'
        for d in START:
            for t in START:
                if d!=t:b.call(d,'add',contact=b.contacts[t],remark='member-'+t)
        for d in ROOTS:b.link(d,2)
        for owner in ROOTS:
            peer=OTHER[owner]
            cases[owner]=[]
            for policy in ('normal','verified','consensus'):
                gid=b.turn(owner,'create',ALL,policy=policy,value=policy+owner,
                    users=[b.key_for(peer),b.key_for(C)])
                b.turn(PAIR[peer],'accept',ALL,gid=gid)
                b.turn(C,'accept',ALL,gid=gid)
                b.refuse(peer,'rename',gid=gid,value='unauthorized')
                b.refuse(PAIR[peer],'avatar',gid=gid,value='unauthorized')
                b.refuse(peer,'remove',gid=gid,value=b.key_for(C))
                b.compare(b.snapshot(ALL),gid,expected)
                cases[owner].append((policy,gid))
    for owner,items in cases.items():
        peer=OTHER[owner]
        offline={peer,PAIR[peer]}
        waiting={}
        with b.sessions('offline-'+owner,[owner,PAIR[owner],C]):
            b.seq[C]=0
            for policy,gid in items:
                for kind in ('rename','avatar'):
                    result=b.call(owner,'group',kind=kind,gid=gid,value=kind+'-'+policy+owner)
                    ids=b.capture(owner,result,ALL)
                    waiting.update(ids)
                    b.flush(owner,ids)
            for d in (PAIR[owner],C):b.call(d,'pull')
            sent=b.call(owner,'poll')['sent']
            keys={b.active[t]['key'] for t in offline}
            require(len(waiting)==24 and all((sent[k][2]=='delivered')==(v[0] not in keys)
                    for k,v in waiting.items()),'incorrect offline status')
        with b.sessions('back-'+owner,ALL):
            b.seq[C]=0
            for d in offline:
                r=b.call(d,'pull')
                require(set(r['received'])&set(waiting)=={k for k,v in waiting.items() if v[0]==r['key']},
                    'incomplete catchup')
            b.delivered(owner,waiting)
            for policy,gid in items:
                b.compare(b.snapshot(ALL),gid,expected)
                audience=ALL
                if policy=='verified':
                    audience=LABELS
                    b.local_action(peer,'trust',gid=gid,value=b.key_for(owner))
                b.turn(peer,'text',audience,gid=gid,value=uuid.uuid4().hex)
    b.finish(ALL)


if __name__=='__main__':main()
