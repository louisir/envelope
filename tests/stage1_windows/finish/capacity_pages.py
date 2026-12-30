"""Observe follow-up automatic sync when a large inbox exceeds the ACK budget."""
from guard_round import require


def metrics(r):
    result=r['sync']
    return tuple(result.get(k,result.get(alt)) for k,alt in (
        ('Pulled','pulled'),('Imported','imported'),('Acknowledged','acked'),
        ('Duplicates','duplicates'),('Quarantined','quarantined')))


def unchanged(before,r,remaining):
    pulled,imported,acked,repeated,quarantined=metrics(r)
    require(pulled==repeated==remaining and 0<acked<=remaining and
            imported==quarantined==0 and not r['sync'].get('deferred_remaining'),'unexpected redelivery')
    require(all(before[k]==r[k] for k in ('account','device','key','messages','contacts')) and
            sorted(before['received'])==sorted(r['received']) and
            {k:v[0] for k,v in before['sent'].items()}=={k:v[0] for k,v in r['sent'].items()},
            'state changed on redelivery')
    return remaining-acked


def observe(b):
    call=b.call
    strict=b.check_sync_result
    def drain(d,op,**kw):
        r=call(d,op,**kw)
        if op!='pull' or b.case not in ('offline','catchup'):return r
        pulled,imported,acked,repeated,quarantined=metrics(r)
        require(pulled==imported and 0<acked<=pulled and repeated==quarantined==0,'first delivery')
        left=pulled-acked
        if not left:return r
        require(pulled>20 and left<=pulled-20,'incomplete first batch')
        original=r
        def retry(actor,action,next_state):
            nonlocal left
            require(actor==d and action=='pull','follow-up only')
            left=unchanged(original,next_state,left)
        b.check_sync_result=retry
        try:
            while left:
                b.log('ack_remainder',dict(actor=d,remaining=left))
                r=call(d,'pull')
        finally:b.check_sync_result=strict
        return r
    b.call=drain


def audit(trace):
    command=None
    pending=None
    repeats=0
    for e in trace:
        x=e['data']
        if e['role']=='command':command=x
        if 'reply' not in x:continue
        r=x['reply']
        actor=e['role']
        if pending:
            d,before,left=pending
            require(actor==d==command['actor'] and command['op']=='pull','missing resync')
            repeats+=left
            left=unchanged(before,r,left)
            pending=(actor,before,left) if left else None
        elif command['op']=='pull' and e['case'] in ('offline','catchup'):
            n,added,acked,duplicates,bad=metrics(r)
            require(n==added and 0<acked<=n and duplicates==bad==0,'first pull')
            if n>acked:
                require(n>20 and acked>=20,'short ack batch')
                pending=(actor,r,n-acked)
        elif 'sync' in r:
            require(not metrics(r)[3],'other repeats')
        command=None
    require(not pending and repeats==sum(e['data']['remaining'] for e in trace
            if e['role']=='ack_remainder'),'retries')
    return repeats

