"""Eight real independent credentials across four machines. Never emulate a ninth physical device."""
from guard_round import ROOTS, LABELS, run, require, rejected, uuid
from history import LINKS

EXTRAS=tuple('Slot'+str(i) for i in range(1,6))
REJECTED='Ninth'
NEW='Replacement'
DROP=EXTRAS[-1]


def owner_for(out):
    return 'U-A' if out.name.startswith('limitA') else 'V-W'


def limit(b):
    owner=owner_for(b.out)
    other=next(t for t in ROOTS if t!=owner)
    added=LINKS+EXTRAS
    extra=EXTRAS+(REJECTED,NEW)
    b.next_store(extra,initial=True)
    for d in extra:b.urls[d]=b.local_url
    original=(*LABELS,*EXTRAS)
    final=(*LABELS,*EXTRAS[:-1],NEW)
    def enroll_one(t,version):
        req=b.call(t,'request')['request']
        approved=b.call(owner,'approve',request=req,challenge=req['challenge'],detail=True)
        response=b.call(t,'complete',approval=approved['approval'],detail=True)
        b.enroll(t,response)
        require(response['account']==b.key_for(owner) and response['roster']==approved['roster']
                and response['version']==version and response['device']==req['device_id']
                and response['contacts']==b.active[owner]['contacts'],'binding '+t)
        roster=approved['roster']
        require(len(roster['devices'])==min(version,8) and
            {x['device_contact']['key_id'] for x in roster['devices']}==
            {b.active[d]['key'] for d in b.active if d!=other},'active device count')
    with b.sessions('enroll',(*original,REJECTED)):
        b.seq.update(dict.fromkeys(extra,0))
        for d in ROOTS:
            r=b.call(d,'root',history=True,detail=True)
            b.enroll(d,r)
            b.contacts[d]=r['roster']['root_contact']
        for d,x in ((owner,other),(other,owner)):
            b.call(d,'add',contact=b.contacts[x],remark='peer-'+x)
        for version,t in enumerate(added,2):
            enroll_one(t,version)
        old=b.active[owner]['roster']
        req=b.call(REJECTED,'request')['request']
        blocked=rejected(b,owner,'approve',request=req,challenge=req['challenge'],detail=True)
        require(blocked['roster']==old and blocked['version']==8 and not blocked['messages'],'ninth accepted')
        require(b.call(REJECTED,'state')['pending'],'ninth bound')
    def turn(d,t,members):
        b.exchange(d,'text',[x for x in members if x!=d],key=b.key_for(t),texts=[uuid.uuid4().hex])
    with b.sessions('eight',original):
        b.seq.update(dict.fromkeys(extra,0))
        require(b.call(owner,'state',detail=True)['roster']==old,'restart roster')
        turn(other,owner,original)
        turn(owner,other,original)
        b.old[DROP]=b.active.pop(DROP)
    with b.sessions('replace',[owner,NEW]):
        b.seq[NEW]=0
        version=b.call(owner,'revoke',device=b.old[DROP]['device'],detail=True)
        require(version['version']==9 and len(version['roster']['devices'])==7 and
                version['roster']['revoked_device_ids']==[b.old[DROP]['device']],'retire')
        enroll_one(NEW,10)
    with b.sessions('old',[DROP]):
        b.seq[DROP]=0
        b.denied(DROP)
    with b.sessions('back',final):
        b.seq.update(dict.fromkeys(extra,0))
        turn(other,owner,final)
        turn(NEW,other,final)
        for d in LINKS:turn(d,other,final)
    with b.sessions('reopen',final):
        b.seq.update(dict.fromkeys(extra,0))
        for d in final:
            r=b.call(d,'rows',detail=True)
            require(len(r['rows'])==(4 if d==NEW else 6),'history '+d)
    print('complete',len(b.ids),flush=True)


if __name__=='__main__':run(limit)
