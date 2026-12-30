"""Account contact deletion while the other account is offline. Private preview samples."""
import json
from store_run import run
from guard_round import LABELS, OTHER, PAIR, require, uuid

FIELDS=('account','contacts','messages','sent','received','version','device','key')


def malformed(card):
    return ['{"version":',json.dumps(dict(card,agreement_public='?')),
            '['*48+'{}'+']'*48,'{"version":1,"contact":"'+('x'*65536)+'"']


def cards(b):
    b.start()
    with b.sessions('previews'):
        for d in LABELS:
            card=b.contacts[OTHER[d]]
            state=b.call(d,'state')
            for attempt in range(2):
                for body in malformed(card):
                    refusal=b.call(d,'preview',sampleText=body,negative=True,reject=True)
                    require(all(state[k]==refusal[k] for k in FIELDS),'preview mutation')
            require(b.call(d,'preview',contact=card)['preview']==card['key_id'],'valid')
    for actor in LABELS:
        with b.sessions('before-'+actor):
            b.snapshot(LABELS)
        with b.sessions('remove-'+actor,[actor,PAIR[actor]]):
            b.change(actor,'delete')
        with b.sessions('restart-'+actor):
            for t in LABELS:
                b.call(t,'pull')
            b.snapshot(LABELS)
            b.change(actor,'add','restored-'+actor)
            b.exchange(actor,'text',[t for t in LABELS if t!=actor],
                       key=b.key_for(OTHER[actor]),texts=[uuid.uuid4().hex])
    b.finish()


if __name__=='__main__':run(cards)

