"""Consensus admission across three successive electorate sizes."""
from guard_round import ROOTS, OTHER, PAIR, LABELS, require, uuid
from session_1230 import run
import account_groups

C='C-W'
GUESTS=(C,'D-W','E-W','F-W')
MEMBERS=(*ROOTS,*GUESTS)
DEVICES=(*LABELS,*GUESTS)


def enroll(b):
    account_groups.EXTRA=GUESTS
    b.next_store(GUESTS,initial=True)
    for d in GUESTS:b.urls[d]=b.local_url
    with b.sessions('enroll',DEVICES):
        b.seq.update(dict.fromkeys(GUESTS,0))
        for d in MEMBERS:
            r=b.call(d,'root',detail=True,history=True)
            b.enroll(d,r)
            b.contacts[d]=r['roster']['root_contact']
        for d in MEMBERS:
            for t in MEMBERS:
                if d!=t:b.call(d,'add',contact=b.contacts[t],remark='new-'+t)
        for d in ROOTS:b.link(d,2)


def ballot(b):
    enroll(b)
    for owner in ROOTS:
        other=OTHER[owner]
        with b.sessions('elect-'+owner,DEVICES):
            b.seq.update(dict.fromkeys(GUESTS,0))
            present=[*LABELS,C]
            gid=b.turn(owner,'create',present,policy='consensus',value='approval',users=[b.key_for(other),b.key_for(C)])
            b.refuse(other,'text',gid=gid,value=uuid.uuid4().hex)
            b.turn(PAIR[other],'accept',present,gid=gid)
            b.turn(C,'accept',present,gid=gid)
            for kind in ('rename','avatar','remove'):
                b.refuse(other,kind,gid=gid,value=b.key_for(C))
            b.turn(owner,'rename',present,gid=gid,value='new name')
            b.turn(owner,'avatar',present,gid=gid,value='new avatar')
            for voter_count,target in enumerate(GUESTS[1:],3):
                present.append(target)
                key=b.key_for(target)
                b.turn(owner,'invite',present,gid=gid,users=[key])
                b.refuse(target,'endorse',gid=gid,value=key)
                b.turn(target,'accept',present,gid=gid)
                expected={b.key_for(d):'active' for d in present}
                expected[key]='accepted'
                b.compare(b.snapshot(present),gid,expected)
                b.refuse(target,'text',gid=gid,value=uuid.uuid4().hex)
                b.refuse(target,'endorse',gid=gid,value=key)
                b.refuse(owner,'endorse',gid=gid,value=key)
                b.turn(other,'endorse',present,gid=gid,value=key)
                if voter_count>=4:
                    b.compare(b.snapshot(present),gid,expected)
                    b.refuse(PAIR[other],'endorse',gid=gid,value=key)
                    b.turn(C,'endorse',present,gid=gid,value=key)
                expected[key]='active'
                b.compare(b.snapshot(present),gid,expected)
                b.turn(target,'text',present,gid=gid,value=uuid.uuid4().hex)
            b.turn(owner,'file',present,gid=gid,value=uuid.uuid4().hex)
    b.finish(DEVICES)


if __name__=='__main__':run(ballot)

