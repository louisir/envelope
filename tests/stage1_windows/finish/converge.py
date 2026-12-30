"""Observe durable deferral and subsequent automatic sync without resending controls."""
import time
import reconnect_group as fixed
from guard_round import HERE, require, s

FILES = ('converge.py','converge_gate.py','converge_review.py')
original_scenario = fixed.reconnect_group


def run(batch):
    call = batch.call
    def pull(d,op,**kw):
        if not (op=='pull' and batch.case.startswith(('back-','offline-')) and d in batch.phones):
            return call(d,op,**kw)
        # Only the phone fixture exposes the encrypted pending-inbox IDs.
        result = call(d,op,gap=True,**kw)
        for delay in (1,2,4):
            pending = set(result['queued'])
            if not pending:
                break
            receipts = set(result['received'])
            require(not receipts.intersection(pending) and
                    result['sync']['deferred_remaining']==len(pending), 'premature receipt')
            batch.log('pending_controls',dict(actor=d,count=len(pending),delay=delay))
            time.sleep(delay)
            result = call(d,op,gap=True,**kw)
            require(receipts<=set(result['received']) and
                    pending==set(result['queued']) | (set(result['received'])-receipts),'control continuity')
        require(not result['queued'] and not result['sync']['deferred_remaining'],'still deferred')
        return result
    batch.call = pull
    original_scenario(batch)


if __name__=='__main__':
    write = fixed.write_new
    def record(path, data):
        if path.name=='candidate.json':
            require(data['scenario']=='reconnect_group','base')
            data = dict(data,extra={**data['extra'], **{
                str((HERE/n).resolve().relative_to(s.run.ROOT)): s.sha(HERE/n) for n in FILES}})
        write(path,data)
    fixed.write_new = record
    fixed.reconnect_group = run
    fixed.main()
