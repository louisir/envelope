"""Test each possible editor while its account companion is stopped."""
import reconnect_group as fixed
from guard_round import HERE, LABELS, PAIR, OTHER, uuid, s, require

FILES = ('offline_book.py', 'offline_book_gate.py', 'offline_book_review.py')


def book(b):
    b.start()
    for actor in LABELS:
        mate = PAIR[actor]
        pair = (actor, mate)
        peer = b.contacts[OTHER[actor]]
        key = peer['key_id']
        with b.sessions('before-'+actor, pair):
            b.change(actor, 'edit', 'start-'+actor)
            b.change(mate, 'edit', 'reply-'+mate)
            b.change(mate, 'delete')
        with b.sessions('away-'+actor, (actor,)):
            waiting = {}
            for op,args in [('add',dict(contact=peer,remark='add-'+actor)),
                            ('edit',dict(key=key,remark='edit-'+actor)),('delete',dict(key=key))]:
                r = b.call(actor,op,**args)
                require(r['contacts']==({} if op=='delete' else {key:args['remark']}),'persist edit')
                fresh = b.capture(actor,r,pair)
                waiting.update(fresh)
                report = b.flush(actor,fresh)
                require(all(report['sent'][i][2]!='delivered' for i in waiting), 'early acknowledgement')
        with b.sessions('catchup-'+actor,pair):
            require(not b.call(mate,'state')['contacts'],'stopped state')
            result = b.call(mate,'pull')
            require(set(waiting)<=set(result['received']) and not result['contacts'], 'catchup')
            b.delivered(actor,waiting)
            for d in pair:
                require(not b.call(d,'pull')['contacts'], 'resurrection')
        with b.sessions('restart-'+actor):
            for d in pair:
                require(not b.call(d,'pull')['contacts'], 'persisted removal')
            b.change(mate,'add','new-'+mate)
            b.exchange(actor,'text',[d for d in LABELS if d!=actor],key=key,texts=[uuid.uuid4().hex])
    b.finish()


if __name__=='__main__':
    original = fixed.write_new
    def record(path,data):
        if path.name=='candidate.json':
            require(data['scenario']=='reconnect_group','base')
            data = dict(data,scenario='offline_book',extra={**data['extra'], **{
                str((HERE/n).resolve().relative_to(s.run.ROOT)): s.sha(HERE/n) for n in FILES}})
        original(path,data)
    fixed.write_new = record
    fixed.reconnect_group = book
    fixed.main()
