"""Private file copies. Untrusted names are metadata only, never source paths."""
from store_run import run
from guard_round import LABELS, OTHER, uuid


def samples(mobile):
    same='重复 中文 01.bin'
    if mobile:
        return [(same,same),(same,same),('长'*140+'.bin','长'*62+'.bin'),
                ('../../目录\\data.bin','.._.._目录_data.bin'),('NUL.txt','_NUL.txt')]
    return [(same,same),(same,same),('a'*160+'.bin','a'*160+'.bin')]


def filenames(b):
    b.start()
    with b.sessions('files'):
        for d in LABELS:
            for raw,_ in samples(d in b.phones):
                b.exchange(d,'file',[t for t in LABELS if t!=d],sampleName=raw,seed=uuid.uuid4().hex,
                           size=8209,key=b.key_for(OTHER[d]))
    b.finish()


if __name__=='__main__':run(filenames)

