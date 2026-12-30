"""Whitespace refusal and multi-line bodies around 4 KiB plus a 32 KiB sample."""
from store_run import run
from guard_round import OTHER, LABELS, require, uuid


def longtext(b):
    b.start()
    with b.sessions('empty'):
        for d in LABELS:
            first=b.call(d,'state')
            for value in ('','   ','\r\n\t','\u3000\u00a0'):
                r=b.call(d,'text',texts=[value],key=b.key_for(OTHER[d]),negative=True,reject=True)
                require(all(first[k]==r[k] for k in ('account','sent','messages','received','contacts')),
                        'whitespace side effect')
    with b.sessions('burst'):
        for d in LABELS:
            marker=d+'-'+uuid.uuid4().hex
            texts=[marker+'x'*(size-len(marker)-1)+'!' for size in (4095,4096,4097,32768)]
            texts.extend(marker+'\n中文✉️ '+str(i) for i in range(6))
            b.exchange(d,'text',[t for t in LABELS if t!=d],texts=texts,key=b.key_for(OTHER[d]))
    b.finish()


if __name__=='__main__':run(longtext)

