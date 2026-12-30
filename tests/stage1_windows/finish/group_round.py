"""Three policies. Stop an owner device after only the first control copy was stored."""
from rounds import LABELS, ROOTS, OTHER, PAIR, main, require, uuid

C='C-W'
ALL=(*LABELS,C)
START=(*ROOTS,C)


def groups(b):
    b.next_store([C],initial=True)
    b.urls[C]=b.local_url
    with b.sessions('enroll',ALL):
        b.seq[C]=0
        for d in START:
            r=b.call(d,'root',detail=True,history=True)
            b.enroll(d,r)
            b.contacts[d]=r['roster']['root_contact']
        for d in START:
            for t in START:
                if d!=t:
                    b.call(d,'add',contact=b.contacts[t],remark='member-'+t)
        for d in ROOTS:
            b.link(d,2)
    expected={b.key_for(d):'active' for d in START}
    for policy in ('normal','verified','consensus'):
        for owner in ROOTS:
            peer=OTHER[owner]
            writer='U-W' if owner=='U-A' else 'V-A'
            case=policy+'-'+owner
            with b.sessions('create-'+case,ALL):
                b.seq[C]=0
                gid=b.turn(owner,'create',ALL,policy=policy,value=case,users=[b.key_for(peer),b.key_for(C)])
                b.turn(PAIR[peer],'accept',ALL,gid=gid)
                b.turn(C,'accept',ALL,gid=gid)
                before=b.snapshot(ALL)
                b.compare(before,gid,expected)
            name='updated-'+case
            posts=b.cut('interrupt-'+case,writer,'group',kind='rename',gid=gid,value=name,nth=2)
            with b.sessions('recover-'+case,ALL):
                b.seq[C]=0
                r=b.call(writer,'rows',snapshot=True)
                g=r['groups'][gid]
                require(g['name']==name and g['epoch']==before[writer]['groups'][gid]['epoch']+1,'atomic group')
                ids=b.capture(writer,r,ALL)
                require(all(p['id'] in ids for p in posts),'same child')
                first=next(t for t in ALL if b.active[t]['key']==ids[posts[0]['id']][0])
                b.call(first,'pull')
                midway=b.snapshot(ALL)
                require({t for t in ALL if midway[t]['groups'][gid]['name']==name}=={first,writer},'partial group')
                b.log('partial',dict(gid=gid,first=first,owner=owner,writer=writer,policy=policy))
                b.flush(writer,ids)
                for t in ALL:
                    if t not in (first,writer):
                        b.call(t,'pull')
                b.delivered(writer,ids)
                b.compare(b.snapshot(ALL),gid,expected)
                if policy=='verified':
                    b.local_action(owner,'trust',gid=gid,value=b.key_for(peer))
                b.turn(owner,'text',LABELS if policy=='verified' else ALL,gid=gid,value=uuid.uuid4().hex)
    b.finish(ALL)


if __name__=='__main__':
    main(groups)

