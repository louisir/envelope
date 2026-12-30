"""Content checks for the follow-up scenarios."""
from collections import Counter
from hashlib import sha256
from verify import must


def scenario_check(name,after,events,sent,barriers):
    if name=='files':
        sources=events('source')
        sizes=[0,1,4194303,4194304,4194305]
        must(len(barriers)==2 and len(events('partial'))==2,'two interruptions')
        must(Counter((s['actor'],s['size']) for s in sources)==
             Counter((d,n) for n in sizes for d in ['U-A','U-W']),'boundary matrix')
        expected=Counter()
        for s in sources:
            seed=s['seed']
            chunk=bytes((73*i+ord(seed[i%32]))&255 for i in range(256))
            size=s['size']
            expected[(sha256((chunk*(size//256+1))[:size]).hexdigest(),size)]+=1
        for d,state in after.items():
            rows=state['rows']
            must(len({m['id'] for m in rows})==10 and
                 Counter((m['hash'],m['size']) for m in rows)==expected,'file hashes '+d)
            must(all(m['direction']==('outgoing' if d[0]=='U' else 'incoming') for m in rows),'direction')
        return dict(sizes=sizes,verified_copies=40,partial_hidden=2)
    if name=='contacts':
        must(len(sent)==24 and not barriers,'contact fanout')
        races=events('race')
        must(len(races)==4,'races')
        for race in races:
            must(race['winner']==max(race['pair'],key=lambda d:after[d]['device']),'device tie break')
        for d,r in after.items():
            owner='U-A' if d[0]=='U' else 'V-W'
            other='V-W' if owner=='U-A' else 'U-A'
            must(r['contacts']=={after[other]['account']:'restored-'+owner} and r['version']==2,'contacts')
            must(len(r['rows'])==len(set(m['id'] for m in r['rows']))==4,'after restore')
        return dict(races=4,pairing_resumed=2,readded=2)
    if name=='groups':
        parts=events('partial')
        must(len(parts)==len(barriers)==6 and len(sent)==118,'group fanout')
        must({(x['policy'],x['owner']) for x in parts}==
             {(p,d) for p in ['normal','verified','consensus'] for d in ['U-A','V-W']},'policy')
        def controls(r):
            return {k:{f:v for f,v in g.items() if f!='trusted'} for k,g in r['groups'].items()}
        reference=controls(after['U-A'])
        must(len(reference)==6 and all(controls(r)==reference for r in after.values()),'control logs')
        for x in parts:
            g=reference[x['gid']]
            must(g['owner']==after[x['owner']]['account'] and g['name']=='updated-'+x['policy']+'-'+x['owner']
                 and g['epoch']==len(g['log']) and set(g['members'].values())=={'active'},'group final')
        for d,r in after.items():
            want={x['gid'] for x in parts if d!='C-W' or x['policy']!='verified'}
            must(len(r['rows'])==len(want) and {m['conversation'] for m in r['rows']}==want,'audience')
        return dict(groups=6,partial_recoveries=6)
    raise ValueError('no check '+name)

