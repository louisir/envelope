"""Two over-limit submissions, restart, then send valid files to each target."""
from rounds import Batch, LABELS, OTHER, HERE, Path, require, uuid, s, sys, write_new


class Refusal(Batch):
    def scenario(self):
        self.start()
        for d in ('U-W','V-A'):
            job=None
            try:
                with self.sessions('refuse-'+d,[d]):
                    job=self.workers[d]
                    r=self.call(d,'state')
                    require(not (r['sent'] or r['received'] or r['messages']),'dirty')
                    self.call(d,'file',key=self.key_for(OTHER[d]),seed=uuid.uuid4().hex,size=64*1024**2+1)
            except RuntimeError as error:
                expected='android error ' if d in self.phones else 'worker error: '
                require(str(error)==expected+d and job is not None,'unexpected error '+type(error).__name__)
                reject,=[e for e in job.events if 'error' in e]
                require(reject['error']==('SecureStoreException' if d in self.phones else 'InvalidDataException'),
                        'unexpected exception type')
                require(job.proc.poll() is not None,'worker did not exit')
            else:
                raise AssertionError('over-limit file accepted')
            self.guard('rejection-'+d)
        with self.sessions('after-refusal'):
            for d in LABELS:
                r=self.call(d,'rows',snapshot=True,detail=True)
                require(not (r['sent'] or r['received'] or r['messages'] or r['rows']),'false success')
            for d in ('U-W','V-A'):
                seed=uuid.uuid4().hex
                self.log('source',dict(actor=d,size=1,seed=seed))
                r=self.call(d,'file',key=self.key_for(OTHER[d]),size=1,seed=seed)
                ids=self.capture(d,r)
                for t in LABELS:
                    if t!=d:
                        self.call(t,'pull')
                self.delivered(d,ids)
        self.finish()


if __name__=='__main__':
    out=Path(sys.argv[2]).resolve()
    frozen=s.lab.read(out.parent/'freeze.json')
    sources=[s.run.ROOT/k for k in frozen['source']]
    require('--vm' in sys.argv and '--probe' not in sys.argv and
            all(s.sha(p)==frozen['source'][str(p.relative_to(s.run.ROOT))] for p in sources),'candidate')
    def manifest(path,data):
        if path.name=='candidate.json':
            files=[HERE/'oversize.py',HERE/'oversize_review.py',HERE.parent/'sync/check/verify.py']
            data=dict(data,scenario='oversize',extra={str(p.relative_to(s.run.ROOT)):s.sha(p) for p in files})
        write_new(path,data)
    s.write_new=manifest
    s.main(Refusal,sources,security=True)
