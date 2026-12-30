"""Isolated P0 test inputs. No private credentials or recovery words in the trace."""
from copy import deepcopy
from rounds import Batch, HERE, Path, s, sys, write_new, require, LABELS, ROOTS, PAIR, OTHER, uuid

BAD=('empty','truncated','version','unknown','public','signature','challenge')
BAD_PACKAGES=('other','roster','certificate','snapshot')
WORDS=('short','word','checksum')


def alter(text):
    return ('A' if text[0]!='A' else 'B')+text[1:]


def rejected(b,d,op,**data):
    r=b.call(d,op,negative=True,reject=True,**data)
    require(r.get('denied') in ('JsonException','JsonReaderException','InvalidDataException','FormatException',
        'CryptographicException','EnvelopeNativeException','InvalidOperationException',
        'SecureStoreException','AndroidMultiDeviceRejected') or
            (data.get('variant')=='snapshot' and r['denied']=='EnvelopeCiphertextRejectedException'),'unexpected refusal '+d+' '+op)
    return r


def guarded(b):
    mates=[PAIR[d] for d in ROOTS]
    with b.sessions('enroll',ROOTS):
        for d in ROOTS:
            r=b.call(d,'root',detail=True,history=True)
            b.enroll(d,r)
            b.contacts[d]=r['roster']['root_contact']
            b.roster(d,r,1,1)
        for d in ROOTS:
            b.call(d,'add',contact=b.contacts[OTHER[d]],remark='original-'+d)
    seen=set()
    for i,case in enumerate(BAD):
        if i:b.next_store(mates)
        with b.sessions('request-'+case):
            for d in ROOTS:
                mate=PAIR[d]
                req=b.call(mate,'request')['request']
                require(req['device_id'] not in seen,'new request')
                seen.add(req['device_id'])
                challenge=req['challenge']
                alter_req=deepcopy(req)
                kw={}
                if case=='empty':kw['raw']=''
                if case=='truncated':kw['raw']='{"version":'
                if case=='version':alter_req['version']=999
                if case=='unknown':alter_req['unexpected_field']=True
                if case=='public':alter_req['device_contact']['agreement_public']=b.contacts[d]['agreement_public']
                if case=='signature':alter_req['signature']=alter(req['signature'])
                if case=='challenge':challenge=alter(challenge)
                r=rejected(b,d,'approve',request=alter_req,challenge=challenge,detail=True,**kw)
                b.roster(d,r,1,1)
                require(not r['sent'] and r['contacts']=={b.key_for(OTHER[d]):'original-'+d},'roster refusal')
    b.next_store(mates)
    packages={}
    with b.sessions('valid'):
        for d in ROOTS:
            mate=PAIR[d]
            req=b.call(mate,'request')['request']
            require(req['device_id'] not in seen,'new valid request')
            seen.add(req['device_id'])
            packages[d]=b.call(d,'approve',request=req,challenge=req['challenge'],detail=True)['approval']
        for d in ROOTS:
            mate=PAIR[d]
            for case in BAD_PACKAGES:
                p=deepcopy(packages[d])
                if case=='other':p=packages[OTHER[d]]
                if case in ('roster','certificate'):p[case]['signature']=alter(p[case]['signature'])
                if case=='snapshot':p['contacts_envelope_b64']=alter(p['contacts_envelope_b64'])
                r=rejected(b,mate,'complete',approval=p,variant=case)
                require(r['pending'] and not r.get('bound') and not r['contacts'] and
                        not r['messages'] and not r['sent'],'incomplete binding')
            r=b.call(mate,'complete',approval=packages[d],detail=True)
            b.enroll(mate,r)
            require(r['roster']==packages[d]['roster'] and r['contacts']==b.active[d]['contacts'],'approved state')
            b.roster(d,r,2,2)
            r=rejected(b,mate,'complete',approval=packages[d],variant='duplicate',detail=True)
            require(not r['pending'] and r['roster']==packages[d]['roster'] and
                    r['contacts']==b.active[d]['contacts'],'duplicate completion')
    with b.sessions('before'):
        for d in ROOTS:b.talk(d)
    with b.sessions('invalid'):
        for d in LABELS:
            initial=b.call(d,'state',detail=True)
            key=b.key_for(OTHER[d])
            good=b.contacts[OTHER[d]]
            for sample in WORDS:
                rejected(b,d,'invalidWords',sample=sample)
            for field in ('agreement_public','signing_public'):
                invalid=dict(good)
                invalid[field]=b.contacts[ROOTS[0] if key!=b.key_for(ROOTS[0]) else ROOTS[1]][field]
                rejected(b,d,'preview',contact=invalid)
            final=b.call(d,'preview',contact=good,detail=True)
            require(final['preview']==key and all(initial[k]==final[k] for k in
                ('roster','messages','contacts','sent','received')),'no mutation')
    with b.sessions('after'):
        for d in LABELS:b.talk(d)
    b.finish()


def run(fn):
    work=Path(sys.argv[1]).resolve(strict=True)
    out=Path(sys.argv[2]).resolve()
    root=s.run.ROOT
    base=root/'artifacts/acceptance/Finish-20261229-2039/v7'
    old=s.lab.read(base/'freeze.json')
    files,relay,etcd=s.bundle(work,release_relay=True)
    require(files.keys()==old['files'].keys() and {k for k,v in files.items() if v!=old['files'][k]}==
            {'Envelope.Windows.Acceptance.dll','Envelope.Windows.Core.dll','Envelope.Windows.dll'} and s.sha(relay)==old['relay'] and s.sha(etcd)==old['etcd'],'host')
    if '--probe' in sys.argv:
        require('--previous' in sys.argv and sys.argv[sys.argv.index('--previous')+1]==old['apk'],'installed APK')
    require(all(s.sha(root/k)==v for k,v in old['source'].items()),'base source')
    sources=[root/k for k in old['source']]+[HERE/'guard_prepare.py',HERE/'guard_round.py',
        root/'apps/envelope_windows/Envelope.Windows.Core/Application/EnvelopeClientEngine.Contacts.cs',
        HERE.parent/'net01/Net01.csproj',HERE.parent/'net01/Multiple.cs',root/'apps/envelope_app/lib/android_multi_device.dart']
    def manifest(path,data):
        if path.name=='candidate.json':
            inputs=[work/'guard-runner/Sync.cs',work/'phone/lib/sync.dart']
            scripts=[HERE/(fn.__name__+'.py'),HERE/(fn.__name__+'_review.py'),HERE/'review.py',HERE.parent/'sync/check/verify.py']
            data=dict(data,scenario=fn.__name__,generated={p.name:s.sha(p) for p in inputs},
                      extra={str(p.relative_to(root)):s.sha(p) for p in scripts})
        write_new(path,data)
    class Run(Batch):
        def scenario(self):fn(self)
    s.write_new=manifest
    s.main(Run,sources,security=True)

