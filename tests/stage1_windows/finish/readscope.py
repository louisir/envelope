"""Read a different conversation first, then check the targeted unread set."""
from switchtrust import setup, ALL, C
from guard_round import LABELS, ROOTS, OTHER, PAIR, uuid, require
from session_1230 import run


def readscope(b):
    setup(b)
    with b.sessions('unread',ALL):
        b.seq[C]=0
        for actor in LABELS:
            bodies=[text+' '+uuid.uuid4().hex for text in ('中文测试','Line one\nLine two','多行📬\n消息✅','English 👋🏼')]
            b.exchange(actor,'text',[t for t in LABELS if t!=actor],key=b.key_for(OTHER[actor]),texts=bodies)
        for owner in ROOTS:
            b.exchange(C,'text',[owner,PAIR[owner]],key=b.key_for(owner),texts=['其他会话 '+uuid.uuid4().hex])
    for phase in ('other','target'):
        with b.sessions(phase,ALL):
            b.seq[C]=0
            b.snapshot(ALL)
            for owner in ROOTS:
                actor=owner if phase=='other' else PAIR[owner]
                peer=C if phase=='other' else OTHER[owner]
                marked=b.exchange(actor,'read',[PAIR[actor]],key=b.key_for(peer))
                require(marked['changed']==(1 if phase=='other' else 8),'read count')
    b.finish(ALL)


if __name__=='__main__':run(readscope)

