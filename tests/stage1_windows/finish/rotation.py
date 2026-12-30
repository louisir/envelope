"""Three members on four real devices plus one isolated local account."""
from rounds import Batch, LABELS, ROOTS, PAIR, OTHER, HERE, Path, require, uuid, s, sys, write_new
from group_round import ALL, START, C


class Rotation(Batch):
    def stage(self,actor,gid,absent):
        waiting={}
        for kind in ('text','file'):
            seed=uuid.uuid4().hex
            r=self.call(actor,'group',kind=kind,gid=gid,value=seed)
            ids=self.capture(actor,r,ALL)
            require(all(v[1]=='replicated' for v in ids.values()),'failed to store group item')
            self.log('item',dict(actor=actor,gid=gid,kind=kind,seed=seed,ids=list(ids),absent=absent))
            waiting.update(ids)
        return waiting

    def scenario(self):
        self.next_store([C],initial=True)
        self.urls[C]=self.local_url
        with self.sessions('enroll',ALL):
            self.seq[C]=0
            for d in START:
                r=self.call(d,'root',detail=True,history=True)
                self.enroll(d,r)
                self.contacts[d]=r['roster']['root_contact']
            for d in START:
                for t in START:
                    if d!=t:
                        self.call(d,'add',contact=self.contacts[t],remark='member-'+t)
            for d in ROOTS:
                self.link(d,2)
        expected={self.key_for(d):'active' for d in START}
        for policy in ('normal','verified','consensus'):
            for owner in ROOTS:
                case=policy+'-'+owner
                peer=OTHER[owner]
                # The peer's associated device leaves after accepting.
                absent=PAIR[peer]
                self.ctx,self.pin=s.run.tls(self.local)
                with self.sessions('create-'+case,ALL):
                    self.seq[C]=0
                    gid=self.turn(owner,'create',ALL,policy=policy,value=case,
                                  users=[self.key_for(peer),self.key_for(C)])
                    self.turn(absent,'accept',ALL,gid=gid)
                    self.turn(C,'accept',ALL,gid=gid)
                    self.compare(self.snapshot(ALL),gid,expected)
                    if policy=='verified':
                        for d in (owner,absent,C):
                            for t in START:
                                if self.key_for(d)!=self.key_for(t):
                                    self.local_action(d,'trust',gid=gid,value=self.key_for(t))
                online=[d for d in ALL if d!=absent]
                with self.sessions('offline-'+case,online):
                    self.seq[C]=0
                    pending={d:self.stage(d,gid,absent) for d in (owner,C)}
                    for d in online:
                        self.call(d,'pull')
                    for d,ids in pending.items():
                        state=self.call(d,'poll')
                        outstanding=[i for i in ids if state['sent'][i][2]!='delivered']
                        require(len(outstanding)==2 and all(ids[i][0]==self.active[absent]['key']
                                for i in outstanding),'wrong partial audience')
                        self.log('waiting',dict(actor=d,gid=gid,absent=absent,ids=outstanding))
                with self.sessions('catchup-'+case,ALL):
                    self.seq[C]=0
                    before=self.call(absent,'rows',snapshot=True)
                    require(not any(m['conversation']==gid for m in before['rows']),'offline received')
                    r=self.call(absent,'pull')
                    require(len(set(r['received'])-set(before['received']))==4,'catch-up count')
                    for d,ids in pending.items():
                        self.delivered(d,ids)
                    reply=self.stage(absent,gid,None)
                    for d in online:
                        self.call(d,'pull')
                    self.delivered(absent,reply)
                    snapshots=self.snapshot(ALL)
                    self.compare(snapshots,gid,expected)
                    require(all(sum(m['conversation']==gid for m in r['rows'])==6
                                for r in snapshots.values()),'group rotation count')
                    self.log('rotation',dict(owner=owner,policy=policy,gid=gid,absent=absent))
                self.guard('group-'+case)
        self.finish(ALL)


if __name__=='__main__':
    out=Path(sys.argv[2]).resolve()
    frozen=s.lab.read(out.parent/'freeze.json')
    sources=[s.run.ROOT/k for k in frozen['source']]
    require('--vm' in sys.argv and '--probe' not in sys.argv and
            all(s.sha(p)==frozen['source'][str(p.relative_to(s.run.ROOT))] for p in sources),'candidate')
    def manifest(path,data):
        if path.name=='candidate.json':
            files=[HERE/'rotation.py',HERE/'rotation_review.py',HERE/'group_round.py',
                   HERE.parent/'history/account_groups.py',HERE.parent/'sync/check/verify.py']
            data=dict(data,scenario='rotation',extra={str(p.relative_to(s.run.ROOT)):s.sha(p) for p in files})
        write_new(path,data)
    s.write_new=manifest
    s.main(Rotation,sources,security=True)
