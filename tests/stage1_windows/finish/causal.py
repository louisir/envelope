"""Queue the complete control locally. Deliver the next group epoch first."""
from receipt_run import run
from guard_round import require, ROOTS, OTHER, PAIR, uuid
from group_round import ALL, START, C


def causal(b):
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
                if d!=t:b.call(d,'add',contact=b.contacts[t],remark='member-'+t)
        for d in ROOTS:b.link(d,2)
    expected={b.key_for(d):'active' for d in START}
    for owner in ROOTS:
        writer,rx=PAIR[owner],PAIR[OTHER[owner]]
        with b.sessions('create-'+owner,ALL):
            b.seq[C]=0
            gid=b.turn(owner,'create',ALL,policy='normal',value='start-'+owner,
                       users=[b.key_for(OTHER[owner]),b.key_for(C)])
            b.turn(rx,'accept',ALL,gid=gid)
            b.turn(C,'accept',ALL,gid=gid)
            before=b.snapshot(ALL)
            b.compare(before,gid,expected)
        name='late-'+owner
        posts=b.cut('hold-'+owner,writer,'group',kind='rename',gid=gid,value=name,nth=1)
        marker=uuid.uuid4().hex
        with b.sessions('ahead-'+owner,[writer]):
            r=b.call(writer,'rows',snapshot=True)
            g=r['groups'][gid]
            require(g['name']==name and g['epoch']==before[writer]['groups'][gid]['epoch']+1,'control')
            ctl=b.capture(writer,r,ALL)
            require(posts[0]['id'] in ctl,'child')
            r=b.call(writer,'group',kind='text',gid=gid,value=marker)
            future=b.capture(writer,r,ALL)
            require(all(r['sent'][i][1]!='replicated' for i in ctl) and
                    all(x[1]=='replicated' for x in future.values()),'order')
        fid,=[k for k,v in future.items() if v[0]==b.active[rx]['key']]
        if rx in b.phones:
            with b.sessions('gap-'+owner,[rx]):
                r=b.call(rx,'pull')
                require(r['sync']['deferred_remaining']==1 and fid not in r['received'] and
                        not any(m[0]==marker for m in r['messages']),'phone pending')
        else:
            posts=b.cut('gap-'+owner,rx,'pull',commit=True)
            require(posts[0]['id']==fid,'pending id')
        with b.sessions('resume-'+owner,ALL):
            b.seq[C]=0
            pending=b.call(rx,'state',gap=True)
            require(pending['queued']==[fid] and not any(m[0]==marker for m in pending['messages']),'durable gap')
            r=b.flush(writer,ctl)
            if rx not in b.phones and r['sent'][fid][2]!='deferred':r=b.call(writer,'poll')
            require(r['sent'][fid][2]==('pending' if rx in b.phones else 'deferred'),'premature result')
            b.log('gap',dict(actor=writer,target=rx,mid=fid,gid=gid,marker=marker,owner=owner))
            check=b.check_sync_result
            def redelivery(d,op,r):
                sync=r.get('sync',{})
                if d!=rx or op!='pull' or not sync.get('Duplicates'):return check(d,op,r)
                expected_ids={k for k,v in {**ctl,**future}.items() if v[0]==r['key']}
                require(sync['Duplicates']==1 and sync['Quarantined']==0 and sync['Imported']==2 and
                        sync['Pulled']==2 and set(r['received'])==set(before[d]['received'])|expected_ids and
                        sum(m[0]==marker for m in r['messages'])==1,'replayed deferred item')
            b.check_sync_result=redelivery
            for d in ALL:
                if d==writer:continue
                for _ in range(3):
                    r=b.call(d,'pull')
                    if any(m[0]==marker for m in r['messages']):break
                require(sum(m[0]==marker for m in r['messages'])==1,'recovery '+d)
            b.check_sync_result=check
            b.delivered(writer,{**ctl,**future})
            b.compare(b.snapshot(ALL),gid,expected)
    b.finish(ALL)


if __name__=='__main__':run(causal)
