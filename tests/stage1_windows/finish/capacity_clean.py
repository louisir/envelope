"""Run the unchanged capacity scenarios with deterministic VM stream ownership."""
from contextlib import ExitStack
from pathlib import Path
import sys

from capacity import capacity, run
from guard_round import require, s, write_new, HERE
import rounds


class ManagedWorker(rounds.Worker):
    def close(self):
        if self.local:return super().close()
        if not hasattr(self,'stdin'):return
        # The batch keeps a reference to its last worker and the worker to the
        # batch. Drop the stream wrappers before cyclic collection can finalize
        # the BytesIO write buffer ahead of its ChannelStdinFile owner.
        with ExitStack() as streams:
            for attr in ('stderr','stdout','stdin'):
                stream=getattr(self,attr)
                streams.callback(stream.close)
            try:
                super().close()
            finally:
                del self.stdin,self.stdout,self.stderr
        self.batch.log(self.label,dict(vm_streams_closed=True))


def main():
    import capacity_relay
    out=Path(sys.argv[2]).resolve()
    require(not out.exists(),'fresh run')
    original=rounds.Worker
    # Record the wrapper separately. The normal launcher and client manifests
    # stay byte-identical to all other group runs.
    manifest=out.with_suffix('.streams.json')
    require(not manifest.exists(),'new wrapper attestation')
    write_new(manifest,{p.name:s.sha(p) for p in [
        HERE/'capacity_clean.py',HERE/'capacity_clean_review.py']})
    try:
        rounds.Worker=ManagedWorker
        if out.parent.name=='capacity':capacity_relay.main(capacity)
        else:run(capacity)
    finally:
        rounds.Worker=original


if __name__=='__main__':main()

