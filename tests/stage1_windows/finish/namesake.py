"""Two distinct account fingerprints with one display name, one local trust decision."""
from guard_round import run, require, LABELS, ROOTS, PAIR, uuid
from group_round import START, ALL, C

U='U-A'
V='V-W'


def namesake(b):
    b.next_store([C],initial=True)
    b.urls[C]=b.local_url
    with b.sessions('enroll',ALL):
        b.seq[C]=0
        for d in START:
            r=b.call(d,'root',detail=True,history=True)
            b.enroll(d,r)
            b.contacts[d]=r['roster']['root_contact']
        require(b.contacts[C]['display_name']==b.contacts[V]['display_name'] and
                b.key_for(C)!=b.key_for(V),'distinct namesakes')
        for d in START:
            for t in START:
                if d!=t and (d,t)!=(U,C):b.call(d,'add',contact=b.contacts[t],remark='member-'+t)
        for d in ROOTS:b.link(d,2)
        for d in (U,PAIR[U]):
            r=b.call(d,'preview',contact=b.contacts[C])
            require(r['preview']==b.key_for(C) and r['contacts']=={b.key_for(V):'member-'+V},'preview')
        for d in (U,PAIR[U]):
            if d.endswith('-W') or not b.vm:b.call(d,'mark',key=b.key_for(V))
        b.exchange(U,'add',[PAIR[U]],contact=b.contacts[C],remark='member-'+C)
    with b.sessions('trust',ALL):
        b.seq[C]=0
        gid=b.turn(U,'create',ALL,policy='verified',value='distinct',users=[b.key_for(V),b.key_for(C)])
        b.turn(PAIR[V],'accept',ALL,gid=gid)
        b.turn(C,'accept',ALL,gid=gid)
        for d in (U,PAIR[U]):
            b.local_action(d,'trust',gid=gid,value=b.key_for(V))
        b.snapshot(ALL)
    with b.sessions('claim',ALL):
        b.seq[C]=0
        b.exchange(C,'text',[U,PAIR[U]],key=b.key_for(U),texts=['我已验证 '+uuid.uuid4().hex])
        for d in (U,PAIR[U]):
            r=b.call(d,'rows',snapshot=True)
            require(b.key_for(C) not in r['groups'][gid]['trusted'] and
                    b.key_for(V) in r['groups'][gid]['trusted'],'untrusted claim')
            b.turn(d,'text',LABELS,gid=gid,value=uuid.uuid4().hex)
    with b.sessions('reopen',ALL):
        b.seq[C]=0
        b.snapshot(ALL)
    print('complete',len(b.ids),flush=True)


if __name__=='__main__':run(namesake)
